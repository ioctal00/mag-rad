/*
 * Drives the unmodified extensions/citracer_pg/src/citus_fetch.c with small
 * PostgreSQL shims (written by tests/test_citus_broadcast_read_native.py).
 * It checks broadcast read_intermediate_result parsing, exact file stat()
 * in the Citus 14 transaction directory, the missing-is-not-zero paths, the
 * unchanged fetch_intermediate_results path, and allocation balance.
 */
#include "postgres.h"

#include <errno.h>
#include <sys/stat.h>
#include <unistd.h>

#include "citracer_pg.h"

bool citracer_enabled = true;
char *DataDir = NULL;
long live_allocations = 0;
static XactCallback registered_callback = NULL;

Oid
GetUserId(void)
{
	return 10;
}

void *
palloc0(Size size)
{
	void *pointer = calloc(1, size);

	if (pointer == NULL)
		abort();
	live_allocations++;
	return pointer;
}

char *
pnstrdup(const char *value, Size length)
{
	char *copy = palloc0(length + 1);

	memcpy(copy, value, length);
	return copy;
}

void
pfree(void *pointer)
{
	live_allocations--;
	free(pointer);
}

MemoryContext
MemoryContextSwitchTo(MemoryContext context)
{
	return context;
}

int
pg_strncasecmp(const char *left, const char *right, size_t length)
{
	return strncasecmp(left, right, length);
}

void
RegisterXactCallback(XactCallback callback, void *argument)
{
	(void) argument;
	registered_callback = callback;
}

void
UnregisterXactCallback(XactCallback callback, void *argument)
{
	(void) callback;
	(void) argument;
	registered_callback = NULL;
}

static int failures = 0;

#define CHECK(condition) \
	do { \
		if (!(condition)) \
		{ \
			fprintf(stderr, "%s:%d: CHECK failed: %s\n", __FILE__, __LINE__, \
					#condition); \
			failures++; \
		} \
	} while (0)

static void
write_file(const char *directory, const char *name, size_t size)
{
	char path[2048];
	FILE *file;
	size_t index;

	snprintf(path, sizeof(path), "%s/%s", directory, name);
	file = fopen(path, "wb");
	if (file == NULL)
		abort();
	for (index = 0; index < size; index++)
		fputc((int) (index & 0xff), file);
	fclose(file);
}

static void
release(CitracerResultCapture *capture)
{
	uint32 index;

	for (index = 0; index < capture->broadcast_result_count; index++)
		pfree(capture->broadcast_results[index].result_id);
	if (capture->broadcast_results != NULL)
		pfree(capture->broadcast_results);
	memset(capture, 0, sizeof(*capture));
}

static void
observe(const char *query_text)
{
	QueryDesc query = {query_text};

	citracer_citus_fetch_observe_query(&query);
}

static void
complete_broadcast(const char *query_text, CitracerResultCapture *capture)
{
	QueryDesc query = {query_text};

	memset(capture, 0, sizeof(*capture));
	capture->kind = CITRACER_RESULT_BROADCAST_READ;
	citracer_citus_broadcast_read_complete(&query, capture);
}

int
main(void)
{
	char root[] = "/tmp/citracer-broadcast-XXXXXX";
	char directory[2048];
	CitracerResultCapture capture;
	const char *worker_task =
		"SELECT count(*) FROM (SELECT intermediate_result.k FROM "
		"read_intermediate_result('1_1'::text, 'binary'::citus_copy_format) "
		"intermediate_result(k integer)) a JOIN public.events_102008 e "
		"USING (k) JOIN READ_INTERMEDIATE_RESULT ( '1_1'::text, "
		"'binary'::citus_copy_format) b(k integer) USING (k) "
		"JOIN pg_catalog.read_intermediate_result('7_2'::text, "
		"'text'::citus_copy_format) c(k integer) USING (k)";
	const char *merge_task =
		"SELECT * FROM read_intermediate_results(ARRAY['repartition_9_1_0']"
		"::text[], 'binary'::citus_copy_format) r(k integer)";
	long baseline;

	if (mkdtemp(root) == NULL)
		return 2;
	DataDir = root;
	snprintf(directory, sizeof(directory), "%s/base", root);
	mkdir(directory, 0700);
	snprintf(directory, sizeof(directory), "%s/base/pgsql_job_cache", root);
	mkdir(directory, 0700);
	snprintf(directory, sizeof(directory),
			 "%s/base/pgsql_job_cache/10_7_42", root);
	mkdir(directory, 0700);
	write_file(directory, "1_1.data", 2621);
	write_file(directory, "repartition_9_1_0.data", 4096);
	write_file(directory, "repartition_9_2_0.data", 1024);

	citracer_citus_fetch_install();
	CHECK(registered_callback != NULL);

	/* Detection: singular call only, schema qualification and case accepted. */
	CHECK(citracer_citus_is_broadcast_read_query(worker_task));
	CHECK(!citracer_citus_is_broadcast_read_query(merge_task));
	CHECK(!citracer_citus_is_broadcast_read_query(
		"SELECT xread_intermediate_result('1_1')"));
	CHECK(!citracer_citus_is_broadcast_read_query(NULL));

	/* Without assign_distributed_transaction_id the directory is unknown. */
	baseline = live_allocations;
	complete_broadcast(worker_task, &capture);
	CHECK(!capture.broadcast_transaction_observed);
	CHECK(capture.broadcast_result_count == 2);
	CHECK(!capture.broadcast_results[0].bytes_observed);
	CHECK(!capture.broadcast_results[1].bytes_observed);
	release(&capture);
	CHECK(live_allocations == baseline);

	observe("SELECT assign_distributed_transaction_id(7, 42, "
			"'2026-12-05 00:00:00+00');");

	/* Exact file sizes; duplicate reference counted once; missing stays null. */
	baseline = live_allocations;
	complete_broadcast(worker_task, &capture);
	CHECK(capture.broadcast_transaction_observed);
	CHECK(capture.broadcast_initiator_node_identifier == 7);
	CHECK(capture.broadcast_transaction_number == 42);
	CHECK(!capture.broadcast_result_id_unparsed);
	CHECK(capture.broadcast_result_count == 2);
	CHECK(strcmp(capture.broadcast_results[0].result_id, "1_1") == 0);
	CHECK(capture.broadcast_results[0].bytes_observed);
	CHECK(capture.broadcast_results[0].file_bytes == 2621);
	CHECK(strcmp(capture.broadcast_results[1].result_id, "7_2") == 0);
	CHECK(!capture.broadcast_results[1].bytes_observed);
	CHECK(capture.broadcast_results[1].file_bytes == 0);
	CHECK(live_allocations == baseline + 3);
	release(&capture);
	CHECK(live_allocations == baseline);

	/* Second completion of the same capture is a no-op. */
	complete_broadcast(worker_task, &capture);
	{
		QueryDesc query = {worker_task};

		citracer_citus_broadcast_read_complete(&query, &capture);
	}
	CHECK(capture.broadcast_result_count == 2);
	release(&capture);

	/* Non-literal or invalid identifiers are reported, never stat()ed. */
	complete_broadcast("SELECT * FROM read_intermediate_result($1, 'binary') r(k int)",
					   &capture);
	CHECK(capture.broadcast_result_id_unparsed);
	CHECK(capture.broadcast_result_count == 0);
	release(&capture);
	complete_broadcast("SELECT * FROM read_intermediate_result('../x', 'binary') r(k int)",
					   &capture);
	CHECK(capture.broadcast_result_id_unparsed);
	CHECK(capture.broadcast_result_count == 0);
	release(&capture);
	complete_broadcast("SELECT * FROM read_intermediate_result('a''b', 'binary') r(k int)",
					   &capture);
	CHECK(capture.broadcast_result_id_unparsed);
	CHECK(capture.broadcast_result_count == 0);
	release(&capture);

	/* A different capture kind is ignored. */
	{
		QueryDesc query = {worker_task};

		memset(&capture, 0, sizeof(capture));
		capture.kind = CITRACER_RESULT_INTERMEDIATE_FETCH;
		citracer_citus_broadcast_read_complete(&query, &capture);
		CHECK(capture.broadcast_result_count == 0);
		CHECK(!capture.broadcast_read_measured);
	}

	/* Reference limit is bounded and reported. */
	{
		char query_text[16384];
		size_t used = 0;
		int index;

		used += snprintf(query_text + used, sizeof(query_text) - used, "SELECT 1");
		for (index = 0; index < CITRACER_MAX_BROADCAST_READ_RESULTS + 3; index++)
			used += snprintf(query_text + used, sizeof(query_text) - used,
							 ", (SELECT count(*) FROM read_intermediate_result('1_%d', 'binary') r(k int))",
							 index + 1);
		baseline = live_allocations;
		complete_broadcast(query_text, &capture);
		CHECK(capture.broadcast_result_count == CITRACER_MAX_BROADCAST_READ_RESULTS);
		CHECK(capture.broadcast_dropped_result_count == 3);
		CHECK(capture.broadcast_results[0].bytes_observed);
		release(&capture);
		CHECK(live_allocations == baseline);
	}

	/* The repartition fetch path keeps its all-or-nothing batch semantics. */
	{
		QueryDesc query = {
			"SELECT bytes FROM fetch_intermediate_results(ARRAY['repartition_9_1_0',"
			"'repartition_9_2_0']::text[], '10.0.0.11', 5432)"
		};

		memset(&capture, 0, sizeof(capture));
		capture.kind = CITRACER_RESULT_INTERMEDIATE_FETCH;
		citracer_citus_fetch_complete(&query, &capture);
		CHECK(capture.fetch_bytes_observed);
		CHECK(capture.fetch_bytes == 5120);
		CHECK(capture.fetch_result_id_count == 2);
		CHECK(capture.fetch_missing_result_file_count == 0);
		CHECK(strcmp(capture.fetch_bytes_source, "target_intermediate_file_stat") == 0);

		query.sourceText =
			"SELECT bytes FROM fetch_intermediate_results(ARRAY['repartition_9_1_0',"
			"'repartition_9_3_0']::text[], '10.0.0.11', 5432)";
		memset(&capture, 0, sizeof(capture));
		capture.kind = CITRACER_RESULT_INTERMEDIATE_FETCH;
		citracer_citus_fetch_complete(&query, &capture);
		CHECK(!capture.fetch_bytes_observed);
		CHECK(capture.fetch_missing_result_file_count == 1);
	}

	/* Transaction end forgets the directory identity. */
	registered_callback(0, NULL);
	complete_broadcast(worker_task, &capture);
	CHECK(!capture.broadcast_transaction_observed);
	CHECK(!capture.broadcast_results[0].bytes_observed);
	release(&capture);

	citracer_citus_fetch_uninstall();
	CHECK(live_allocations == 0);

	snprintf(directory, sizeof(directory),
			 "rm -rf '%s'", root);
	if (system(directory) != 0)
		failures++;
	if (failures > 0)
		return 1;
	printf("broadcast read harness passed\n");
	return 0;
}
