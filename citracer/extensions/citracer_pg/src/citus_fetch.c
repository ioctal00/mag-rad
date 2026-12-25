#include "postgres.h"

#include <ctype.h>
#include <errno.h>
#include <sys/stat.h>

#include "access/xact.h"
#include "miscadmin.h"

#include "citracer_pg.h"

#define CITRACER_CITUS_FETCH_FUNCTION "fetch_intermediate_results"
#define CITRACER_CITUS_ASSIGN_FUNCTION "assign_distributed_transaction_id"
#define CITRACER_CITUS_BROADCAST_READ_FUNCTION "read_intermediate_result"

typedef struct CitracerDistributedTransaction
{
	bool valid;
	uint32 initiator_node_identifier;
	uint64 transaction_number;
} CitracerDistributedTransaction;

static CitracerDistributedTransaction current_distributed_transaction;
static bool xact_callback_installed = false;

static const char *find_case_insensitive(const char *value, const char *needle);
static bool parse_distributed_transaction(const char *query_text,
										  uint32 *initiator_node_identifier,
										  uint64 *transaction_number);
static bool result_id_is_valid(const char *result_id);
static bool intermediate_result_file_size(const char *result_id,
										  bool *exists, uint64 *file_bytes);
static const char *next_broadcast_read_argument(const char *query_text,
												const char *cursor);
static bool measure_fetch_files(const char *query_text,
								uint64 *batch_bytes,
								uint32 *result_id_count,
								uint32 *missing_result_file_count);
static void citracer_citus_xact_callback(XactEvent event, void *argument);

void
citracer_citus_fetch_install(void)
{
	if (!xact_callback_installed)
	{
		RegisterXactCallback(citracer_citus_xact_callback, NULL);
		xact_callback_installed = true;
	}
}

void
citracer_citus_fetch_uninstall(void)
{
	if (xact_callback_installed)
	{
		UnregisterXactCallback(citracer_citus_xact_callback, NULL);
		xact_callback_installed = false;
	}
	MemSet(&current_distributed_transaction, 0,
		   sizeof(current_distributed_transaction));
}

void
citracer_citus_fetch_observe_query(QueryDesc *query_desc)
{
	uint32 initiator_node_identifier;
	uint64 transaction_number;
	const char *query_text;

	if (!citracer_enabled || query_desc == NULL)
		return;
	query_text = query_desc->sourceText;
	if (query_text == NULL || query_text[0] == '\0')
		return;
	if (!parse_distributed_transaction(query_text, &initiator_node_identifier,
									   &transaction_number))
		return;
	current_distributed_transaction.valid = true;
	current_distributed_transaction.initiator_node_identifier =
		initiator_node_identifier;
	current_distributed_transaction.transaction_number = transaction_number;
}

void
citracer_citus_fetch_complete(QueryDesc *query_desc,
								CitracerResultCapture *capture)
{
	uint64 batch_bytes = 0;
	uint32 result_id_count = 0;
	uint32 missing_result_file_count = 0;
	const char *query_text;

	if (capture == NULL ||
		capture->kind != CITRACER_RESULT_INTERMEDIATE_FETCH ||
		capture->fetch_bytes_observed)
		return;
	query_text = query_desc != NULL ? query_desc->sourceText : NULL;
	if (!measure_fetch_files(query_text, &batch_bytes, &result_id_count,
							 &missing_result_file_count))
	{
		capture->fetch_result_id_count = result_id_count;
		capture->fetch_missing_result_file_count = missing_result_file_count;
		return;
	}
	capture->fetch_bytes_observed = true;
	capture->fetch_bytes = batch_bytes;
	capture->fetch_bytes_source = "target_intermediate_file_stat";
	capture->fetch_result_id_count = result_id_count;
}

static const char *
find_case_insensitive(const char *value, const char *needle)
{
	Size needle_length;
	const char *cursor;
	unsigned char first_lower;
	unsigned char first_upper;

	if (value == NULL || needle == NULL || needle[0] == '\0')
		return NULL;
	/* Fast path: Citus emits lowercase function names; glibc strstr is SIMD. */
	cursor = strstr(value, needle);
	if (cursor != NULL)
		return cursor;
	needle_length = strlen(needle);
	first_lower = (unsigned char) tolower((unsigned char) needle[0]);
	first_upper = (unsigned char) toupper((unsigned char) needle[0]);
	for (cursor = value; *cursor != '\0'; cursor++)
	{
		unsigned char c = (unsigned char) *cursor;

		if ((c == first_lower || c == first_upper) &&
			pg_strncasecmp(cursor, needle, needle_length) == 0)
			return cursor;
	}
	return NULL;
}

static bool
parse_distributed_transaction(const char *query_text,
							  uint32 *initiator_node_identifier,
							  uint64 *transaction_number)
{
	const char *cursor = find_case_insensitive(query_text,
		CITRACER_CITUS_ASSIGN_FUNCTION);
	char *end = NULL;
	unsigned long initiator;
	unsigned long long transaction;

	if (cursor == NULL || (cursor = strchr(cursor, '(')) == NULL)
		return false;
	cursor++;
	errno = 0;
	initiator = strtoul(cursor, &end, 10);
	if (errno != 0 || end == cursor || initiator > PG_UINT32_MAX)
		return false;
	while (*end == ' ' || *end == '\t')
		end++;
	if (*end++ != ',')
		return false;
	while (*end == ' ' || *end == '\t')
		end++;
	cursor = end;
	errno = 0;
	transaction = strtoull(cursor, &end, 10);
	if (errno != 0 || end == cursor || transaction == 0)
		return false;
	*initiator_node_identifier = (uint32) initiator;
	*transaction_number = (uint64) transaction;
	return true;
}

static bool
result_id_is_valid(const char *result_id)
{
	const unsigned char *cursor = (const unsigned char *) result_id;

	if (result_id == NULL || result_id[0] == '\0')
		return false;
	for (; *cursor != '\0'; cursor++)
	{
		if (!(isalnum(*cursor) || *cursor == '_' || *cursor == '-'))
			return false;
	}
	return true;
}

static bool
measure_fetch_files(const char *query_text, uint64 *batch_bytes,
					uint32 *result_id_count,
					uint32 *missing_result_file_count)
{
	const char *function;
	const char *array_start;
	const char *array_end;
	const char *cursor;
	uint64 total = 0;
	uint32 count = 0;
	uint32 missing = 0;

	if (!current_distributed_transaction.valid || query_text == NULL)
		return false;
	function = find_case_insensitive(query_text, CITRACER_CITUS_FETCH_FUNCTION);
	if (function == NULL)
		return false;
	array_start = find_case_insensitive(function, "array[");
	if (array_start == NULL || (array_end = strchr(array_start, ']')) == NULL)
		return false;
	cursor = array_start + strlen("array[");
	while (cursor < array_end)
	{
		const char *quote = memchr(cursor, '\'', array_end - cursor);
		const char *end_quote;
		char *result_id;
		bool file_exists;
		uint64 file_bytes;
		Size result_id_length;

		if (quote == NULL)
			break;
		end_quote = memchr(quote + 1, '\'', array_end - quote - 1);
		if (end_quote == NULL)
			return false;
		result_id_length = end_quote - quote - 1;
		result_id = pnstrdup(quote + 1, result_id_length);
		if (!result_id_is_valid(result_id))
		{
			pfree(result_id);
			return false;
		}
		count++;
		if (!intermediate_result_file_size(result_id, &file_exists, &file_bytes))
		{
			pfree(result_id);
			return false;
		}
		if (!file_exists)
			missing++;
		else
			total += file_bytes;
		pfree(result_id);
		cursor = end_quote + 1;
	}
	*result_id_count = count;
	*missing_result_file_count = missing;
	if (count == 0 || missing > 0)
		return false;
	*batch_bytes = total;
	return true;
}

/*
 * Size of one intermediate-result file in the current distributed
 * transaction's directory, using Citus 14's IntermediateResultsDirectory()
 * layout: base/pgsql_job_cache/<user>_<initiator>_<transaction>/<id>.data.
 * Returns false when no transaction identity was observed in this backend or
 * the path does not fit; *exists reports whether stat() found the file.
 */
static bool
intermediate_result_file_size(const char *result_id, bool *exists,
							  uint64 *file_bytes)
{
	char file_name[MAXPGPATH];
	struct stat file_stat;

	*exists = false;
	*file_bytes = 0;
	if (!current_distributed_transaction.valid)
		return false;
	if (snprintf(file_name, sizeof(file_name),
				 "%s/base/pgsql_job_cache/%u_%u_" UINT64_FORMAT "/%s.data",
				 DataDir, GetUserId(),
				 current_distributed_transaction.initiator_node_identifier,
				 current_distributed_transaction.transaction_number,
				 result_id) >= (int) sizeof(file_name))
		return false;
	if (stat(file_name, &file_stat) != 0 || file_stat.st_size < 0)
		return true;
	*exists = true;
	*file_bytes = (uint64) file_stat.st_size;
	return true;
}

/*
 * Return the first character after "(" of the next singular
 * read_intermediate_result call at or after cursor. The array function
 * read_intermediate_results (repartition merge input) is not matched.
 */
static const char *
next_broadcast_read_argument(const char *query_text, const char *cursor)
{
	Size name_length = strlen(CITRACER_CITUS_BROADCAST_READ_FUNCTION);

	/*
	 * Scan in text order. find_case_insensitive() prefers a later lowercase
	 * match, which would skip an earlier differently-cased call here.
	 */
	for (; cursor != NULL && *cursor != '\0'; cursor++)
	{
		const char *after;
		bool preceded_by_identifier;

		if ((*cursor != 'r' && *cursor != 'R') ||
			pg_strncasecmp(cursor, CITRACER_CITUS_BROADCAST_READ_FUNCTION,
						   name_length) != 0)
			continue;
		after = cursor + name_length;
		preceded_by_identifier = cursor > query_text &&
			(isalnum((unsigned char) cursor[-1]) || cursor[-1] == '_' ||
			 cursor[-1] == '$');
		while (*after == ' ' || *after == '\t' || *after == '\n' ||
			   *after == '\r')
			after++;
		if (!preceded_by_identifier && *after == '(')
			return after + 1;
		cursor += name_length - 1;
	}
	return NULL;
}

bool
citracer_citus_is_broadcast_read_query(const char *query_text)
{
	return query_text != NULL &&
		next_broadcast_read_argument(query_text, query_text) != NULL;
}

/*
 * Record the exact size of each distinct broadcast intermediate-result file
 * named by read_intermediate_result('<id>', ...) in this statement. On a
 * Citus 14 worker the file was written by the coordinator's
 * COPY "<id>" FROM STDIN WITH (format result) in the same distributed
 * transaction and is removed only at transaction end, so it is still present
 * at ExecutorEnd. No directory scan and no estimate: an unobserved
 * transaction identity or a missing file leaves that result's bytes null.
 */
void
citracer_citus_broadcast_read_complete(QueryDesc *query_desc,
										CitracerResultCapture *capture)
{
	const char *query_text;
	const char *cursor;
	MemoryContext old_context;

	if (capture == NULL || capture->kind != CITRACER_RESULT_BROADCAST_READ ||
		capture->broadcast_read_measured)
		return;
	capture->broadcast_read_measured = true;
	query_text = query_desc != NULL ? query_desc->sourceText : NULL;
	if (query_text == NULL)
	{
		capture->broadcast_result_id_unparsed = true;
		return;
	}
	if (current_distributed_transaction.valid)
	{
		capture->broadcast_transaction_observed = true;
		capture->broadcast_initiator_node_identifier =
			current_distributed_transaction.initiator_node_identifier;
		capture->broadcast_transaction_number =
			current_distributed_transaction.transaction_number;
	}
	old_context = MemoryContextSwitchTo(capture->memory_context);
	cursor = query_text;
	while ((cursor = next_broadcast_read_argument(query_text, cursor)) != NULL)
	{
		const char *end_quote;
		char *result_id;
		uint32 index;
		bool duplicate = false;
		CitracerBroadcastReadResult *item;

		while (*cursor == ' ' || *cursor == '\t' || *cursor == '\n' ||
			   *cursor == '\r')
			cursor++;
		if (*cursor != '\'' ||
			(end_quote = strchr(cursor + 1, '\'')) == NULL ||
			end_quote[1] == '\'')
		{
			capture->broadcast_result_id_unparsed = true;
			continue;
		}
		result_id = pnstrdup(cursor + 1, end_quote - cursor - 1);
		cursor = end_quote + 1;
		if (!result_id_is_valid(result_id))
		{
			capture->broadcast_result_id_unparsed = true;
			pfree(result_id);
			continue;
		}
		for (index = 0; index < capture->broadcast_result_count; index++)
		{
			if (strcmp(capture->broadcast_results[index].result_id,
					   result_id) == 0)
			{
				duplicate = true;
				break;
			}
		}
		if (duplicate)
		{
			pfree(result_id);
			continue;
		}
		if (capture->broadcast_result_count >=
			CITRACER_MAX_BROADCAST_READ_RESULTS)
		{
			capture->broadcast_dropped_result_count++;
			pfree(result_id);
			continue;
		}
		if (capture->broadcast_results == NULL)
			capture->broadcast_results = palloc0(
				sizeof(CitracerBroadcastReadResult) *
				CITRACER_MAX_BROADCAST_READ_RESULTS);
		item = &capture->broadcast_results[capture->broadcast_result_count++];
		item->result_id = result_id;
		(void) intermediate_result_file_size(result_id, &item->bytes_observed,
											 &item->file_bytes);
	}
	MemoryContextSwitchTo(old_context);
}

static void
citracer_citus_xact_callback(XactEvent event, void *argument)
{
	(void) event;
	(void) argument;
	MemSet(&current_distributed_transaction, 0,
		   sizeof(current_distributed_transaction));
}
