#include "postgres.h"

#include "access/parallel.h"
#include "access/xact.h"
#include "catalog/pg_type_d.h"
#include "executor/instrument.h"
#include "executor/spi.h"
#include "executor/tuptable.h"
#include "tcop/dest.h"
#include "utils/builtins.h"
#include "utils/errcodes.h"
#include "utils/guc.h"
#include "utils/memutils.h"

#include "citracer_pg.h"

static ExecutorStart_hook_type previous_ExecutorStart = NULL;
static ExecutorRun_hook_type previous_ExecutorRun = NULL;
static ExecutorFinish_hook_type previous_ExecutorFinish = NULL;
static ExecutorEnd_hook_type previous_ExecutorEnd = NULL;
static int nesting_level = 0;
static int executor_start_depth = 0;
static int executor_end_depth = 0;
static uint64 backend_statement_sequence = 0;

typedef struct CitracerQueryCaptureState
{
	QueryDesc *query_desc;
	int captured_nesting_level;
	uint64 backend_statement_sequence;
	bool parent_sequence_valid;
	const char *parent_link_status;
	uint64 parent_backend_statement_sequence;
	TimestampTz started_at;
	bool terminal_event_emitted;
	bool fast_instr_installed;
	char *source_sha256;
	CitracerEventContext event_context;
	CitracerResultCapture result_capture;
	CitracerExecutorTiming executor_timing;
	CitracerTcpCapture tcp_capture;
	DestReceiver *original_receiver;
	DestReceiver *capture_receiver;
	MemoryContextCallback context_reset_callback;
	struct CitracerQueryCaptureState *next;
} CitracerQueryCaptureState;

static CitracerQueryCaptureState *active_capture_state = NULL;

typedef struct CitracerDestReceiver
{
	DestReceiver pub;
	DestReceiver *delegate;
	CitracerResultCapture *capture;
} CitracerDestReceiver;

static CitracerQueryCaptureState *capture_states = NULL;

static bool citracer_capture_decision(QueryDesc *query_desc,
								 CitracerEventContext *event_context);
static CitracerQueryCaptureState *remember_capture_state(
	QueryDesc *query_desc, int captured_nesting_level,
	const CitracerEventContext *event_context);
static CitracerQueryCaptureState *capture_parent_for_level(int captured_nesting_level);
static CitracerQueryCaptureState *take_capture_state(QueryDesc *query_desc);
static CitracerQueryCaptureState *find_capture_state(QueryDesc *query_desc);
static void remove_capture_state(CitracerQueryCaptureState *state);
static void citracer_query_context_reset(void *argument);
static void emit_lifecycle_safely(CitracerQueryCaptureState *state,
									  const char *status, const char *reason);
static const char *executor_abort_reason(const char *fallback);
static bool citracer_is_citus_internal_session(void);
static bool citracer_is_citus_control_statement(QueryDesc *query_desc);
static bool citracer_is_control_session(void);
static bool citracer_application_trace_id(char *trace_id, Size trace_id_size);
static void citracer_attach_exact_capture_scope(CitracerEventContext *event_context);
static CitracerTracePropagationStatus citracer_prepare_worker_trace_propagation(
	const char *trace_id);
static bool contains_case_insensitive(const char *value, const char *needle);
static CitracerResultKind result_kind_for_query(QueryDesc *query_desc);
static void install_result_receiver(CitracerQueryCaptureState *state);
static bool citracer_receive_slot(TupleTableSlot *slot, DestReceiver *receiver);
static void citracer_receiver_startup(DestReceiver *receiver, int operation,
									 TupleDesc typeinfo);
static void citracer_receiver_shutdown(DestReceiver *receiver);
static void citracer_receiver_destroy(DestReceiver *receiver);
static void capture_partition_result(TupleTableSlot *slot,
									 CitracerResultCapture *capture);
static void capture_fetch_result(TupleTableSlot *slot,
									CitracerResultCapture *capture);
static AttrNumber result_attribute_number(TupleDesc descriptor,
									  const char *name, Oid expected_type);
static void citracer_ExecutorStart(QueryDesc *query_desc, int eflags);
static void citracer_ExecutorStartInner(QueryDesc *query_desc, int eflags);
static void citracer_ExecutorRun(QueryDesc *query_desc, ScanDirection direction,
								 uint64 count);
static void citracer_ExecutorFinish(QueryDesc *query_desc);
static void citracer_ExecutorEnd(QueryDesc *query_desc);
static void citracer_ExecutorEndInner(QueryDesc *query_desc);

void
citracer_install_hooks(void)
{
	citracer_citus_fetch_install();
	citracer_explain_hook_install();
	previous_ExecutorStart = ExecutorStart_hook;
	ExecutorStart_hook = citracer_ExecutorStart;
	previous_ExecutorRun = ExecutorRun_hook;
	ExecutorRun_hook = citracer_ExecutorRun;
	previous_ExecutorFinish = ExecutorFinish_hook;
	ExecutorFinish_hook = citracer_ExecutorFinish;
	previous_ExecutorEnd = ExecutorEnd_hook;
	ExecutorEnd_hook = citracer_ExecutorEnd;
}

void
citracer_uninstall_hooks(void)
{
	ExecutorStart_hook = previous_ExecutorStart;
	ExecutorRun_hook = previous_ExecutorRun;
	ExecutorFinish_hook = previous_ExecutorFinish;
	ExecutorEnd_hook = previous_ExecutorEnd;
	citracer_explain_hook_uninstall();
	citracer_citus_fetch_uninstall();
}

static bool
citracer_capture_decision(QueryDesc *query_desc,
							  CitracerEventContext *event_context)
{
	uint32 fast_flags;
	bool app_starts_with_c;

	if (!citracer_enabled || IsParallelWorker())
		return false;
	fast_flags = citracer_queue_fast_flags();
	if (fast_flags & CITRACER_FLAG_SPOOL_GUARD)
		return false;
	if (nesting_level > 0 && !citracer_capture_nested)
		return false;
	app_starts_with_c = (application_name != NULL && application_name[0] == 'c');
	if (app_starts_with_c && citracer_is_control_session())
		return false;
	if (citracer_trace_id != NULL && citracer_trace_id[0] != '\0')
	{
		bool citus_internal = app_starts_with_c && citracer_is_citus_internal_session();

		if (citus_internal && !citracer_capture_citus_control &&
			citracer_is_citus_control_statement(query_desc))
			return false;
		MemSet(event_context, 0, sizeof(*event_context));
		strlcpy(event_context->trace_id, citracer_trace_id,
				sizeof(event_context->trace_id));
		event_context->capture_mode = citus_internal ?
			CITRACER_CAPTURE_EXACT_PROPAGATED : CITRACER_CAPTURE_EXACT_SESSION;
		if (fast_flags & CITRACER_FLAG_WINDOW_ACTIVE)
			citracer_attach_exact_capture_scope(event_context);
		return true;
	}
	if (app_starts_with_c)
	{
		char marker[CITRACER_CAPTURE_ID_MAX + 1];

		if (citracer_application_trace_id(marker, sizeof(marker)))
		{
			MemSet(event_context, 0, sizeof(*event_context));
			strlcpy(event_context->trace_id, marker,
					sizeof(event_context->trace_id));
			event_context->capture_mode = CITRACER_CAPTURE_EXACT_FDW_MARKER;
			if (fast_flags & CITRACER_FLAG_WINDOW_ACTIVE)
				citracer_attach_exact_capture_scope(event_context);
			return true;
		}
	}
	if ((fast_flags & (CITRACER_FLAG_WINDOW_UNTRACED | CITRACER_FLAG_WINDOW_CITUS)) == 0)
		return false;
	{
		CitracerCaptureWindow window;
		bool citus_internal = app_starts_with_c && citracer_is_citus_internal_session();

		if ((citus_internal && (fast_flags & CITRACER_FLAG_WINDOW_CITUS) == 0) ||
			(!citus_internal && (fast_flags & CITRACER_FLAG_WINDOW_UNTRACED) == 0))
			return false;
		MemSet(event_context, 0, sizeof(*event_context));
		if (citracer_capture_window_snapshot(&window) &&
			((citus_internal && window.include_citus_internal) ||
			 (!citus_internal && window.include_untraced)))
		{
			bool selected = citracer_capture_citus_control ||
				!citracer_is_citus_control_statement(query_desc);

			if (selected)
			{
				event_context->window_active = true;
				event_context->capture_mode = CITRACER_CAPTURE_CANDIDATE_WINDOW;
				event_context->capture_window_generation = window.generation;
				strlcpy(event_context->capture_window_id, window.capture_id,
						sizeof(event_context->capture_window_id));
			}
			return selected;
		}
	}
	return false;
}

static void
citracer_attach_exact_capture_scope(CitracerEventContext *event_context)
{
	CitracerCaptureWindow window;
	bool available;

	available = citracer_capture_window_snapshot(&window);
	if ((!available && !window.budget_exhausted) ||
		window.include_untraced || window.include_citus_internal)
		return;
	event_context->window_active = true;
	event_context->capture_window_generation = window.generation;
	strlcpy(event_context->capture_window_id, window.capture_id,
			sizeof(event_context->capture_window_id));
}

/*
 * postgres_fdw carries the exact marker to a regional coordinator, but Citus
 * opens separate task sessions.  Citus' public SET LOCAL propagation contract
 * bridges that final hop without relying on a Citus-private symbol or patch.
 */
static CitracerTracePropagationStatus
citracer_prepare_worker_trace_propagation(const char *trace_id)
{
	const char *citus_setting;
	char *quoted_trace_id;
	char *set_trace_id;
	int result;

	if (!citracer_propagate_trace_id)
		return CITRACER_PROPAGATION_DISABLED;
	if (trace_id == NULL || trace_id[0] == '\0' || nesting_level != 0 ||
		citracer_node_role == NULL ||
		strcmp(citracer_node_role, "coordinator") != 0)
		return CITRACER_PROPAGATION_NOT_APPLICABLE;
	if (!IsTransactionBlock())
		return CITRACER_PROPAGATION_NOT_IN_TRANSACTION;
	citus_setting = GetConfigOptionByName("citus.propagate_set_commands", NULL, true);
	if (citus_setting == NULL)
		return CITRACER_PROPAGATION_UNSUPPORTED;

	result = SPI_connect();
	if (result != SPI_OK_CONNECT)
		ereport(ERROR,
				(errmsg("citracer_pg could not enter SPI for exact Citus trace propagation")));
	result = SPI_execute("SET LOCAL citus.propagate_set_commands = 'local'", false, 0);
	if (result < 0)
		ereport(ERROR,
				(errmsg("citracer_pg could not enable Citus SET LOCAL propagation")));
	quoted_trace_id = quote_literal_cstr(trace_id);
	set_trace_id = psprintf("SET LOCAL citracer.trace_id = %s", quoted_trace_id);
	result = SPI_execute(set_trace_id, false, 0);
	if (result < 0)
		ereport(ERROR,
				(errmsg("citracer_pg could not propagate the exact trace identity")));
	if (SPI_finish() != SPI_OK_FINISH)
		ereport(ERROR,
				(errmsg("citracer_pg could not leave SPI after exact Citus trace propagation")));

	return CITRACER_PROPAGATION_APPLIED;
}

static CitracerQueryCaptureState *
remember_capture_state(QueryDesc *query_desc, int captured_nesting_level,
					   const CitracerEventContext *event_context)
{
	MemoryContext old_context;
	CitracerQueryCaptureState *state;
	CitracerQueryCaptureState *parent;

	old_context = MemoryContextSwitchTo(query_desc->estate->es_query_cxt);
	state = palloc0(sizeof(*state));
	MemoryContextSwitchTo(old_context);
	state->query_desc = query_desc;
	state->captured_nesting_level = captured_nesting_level;
	state->backend_statement_sequence = ++backend_statement_sequence;
	parent = capture_parent_for_level(captured_nesting_level);
	state->parent_link_status = captured_nesting_level == 0 ?
		"explicit_root" : "incomplete";
	if (parent != NULL)
	{
		if (parent->captured_nesting_level == captured_nesting_level - 1)
			state->parent_link_status = "captured_parent";
		state->parent_sequence_valid = true;
		state->parent_backend_statement_sequence =
			parent->backend_statement_sequence;
	}
	/* Start/End and EXPLAIN hooks can run SQL outside the legacy Run depth. */
	if (executor_start_depth > 1 || executor_end_depth > 0)
		state->parent_link_status = "incomplete";
	state->event_context = *event_context;
	if (query_desc->sourceText != NULL)
	{
		old_context = MemoryContextSwitchTo(query_desc->estate->es_query_cxt);
		state->source_sha256 = citracer_text_sha256(
			query_desc->sourceText, strlen(query_desc->sourceText));
		MemoryContextSwitchTo(old_context);
	}
	state->started_at = GetCurrentTimestamp();
	state->result_capture.memory_context = query_desc->estate->es_query_cxt;
	state->executor_timing.enabled = citracer_capture_executor_segments;
	state->executor_timing.memory_context = query_desc->estate->es_query_cxt;
	if (captured_nesting_level == 0 && citracer_capture_tcp_info &&
		citracer_node_role != NULL && strcmp(citracer_node_role, "gac") == 0)
		citracer_tcp_capture_start(&state->tcp_capture);
	state->context_reset_callback.func = citracer_query_context_reset;
	state->context_reset_callback.arg = state;
	MemoryContextRegisterResetCallback(query_desc->estate->es_query_cxt,
								   &state->context_reset_callback);
	state->next = capture_states;
	capture_states = state;
	return state;
}

static CitracerQueryCaptureState *
capture_parent_for_level(int captured_nesting_level)
{
	if (captured_nesting_level <= 0)
		return NULL;
	if (active_capture_state != NULL &&
		active_capture_state->captured_nesting_level < captured_nesting_level)
		return active_capture_state;
	return NULL;
}

static CitracerQueryCaptureState *
find_capture_state(QueryDesc *query_desc)
{
	CitracerQueryCaptureState *state;

	for (state = capture_states; state != NULL; state = state->next)
	{
		if (state->query_desc == query_desc)
			return state;
	}
	return NULL;
}

static CitracerQueryCaptureState *
take_capture_state(QueryDesc *query_desc)
{
	CitracerQueryCaptureState **link = &capture_states;

	while (*link != NULL)
	{
		CitracerQueryCaptureState *state = *link;

		if (state->query_desc == query_desc)
		{
			*link = state->next;
			return state;
		}
		link = &state->next;
	}
	return NULL;
}

static void
remove_capture_state(CitracerQueryCaptureState *state)
{
	CitracerQueryCaptureState **link = &capture_states;

	while (*link != NULL)
	{
		if (*link == state)
		{
			*link = state->next;
			return;
		}
		link = &(*link)->next;
	}
}

static void
citracer_query_context_reset(void *argument)
{
	CitracerQueryCaptureState *state = (CitracerQueryCaptureState *) argument;

	citracer_fdw_network_cleanup(&state->tcp_capture);
	remove_capture_state(state);
}

static void
emit_lifecycle_safely(CitracerQueryCaptureState *state,
					 const char *status, const char *reason)
{
	if (state == NULL || state->terminal_event_emitted)
		return;
	PG_TRY();
	{
		citracer_capture_lifecycle_event(
			state->query_desc, state->captured_nesting_level,
			state->backend_statement_sequence, state->parent_sequence_valid,
			state->parent_backend_statement_sequence, &state->event_context,
			state->started_at, status, reason, &state->executor_timing,
			state->parent_link_status, state->source_sha256);
	}
	PG_CATCH();
	{
		FlushErrorState();
	}
	PG_END_TRY();
	if (strcmp(status, "started") != 0)
		state->terminal_event_emitted = true;
}

static const char *
executor_abort_reason(const char *fallback)
{
	return geterrcode() == ERRCODE_QUERY_CANCELED ? "query_canceled" : fallback;
}

static bool
citracer_is_control_session(void)
{
	return application_name != NULL &&
		(strncmp(application_name, "citracer_agent_", 15) == 0 ||
		 strncmp(application_name, "citracer_control_", 17) == 0);
}

static bool
citracer_application_trace_id(char *trace_id, Size trace_id_size)
{
	static const char prefix[] = "citracer-trace:";
	const char *cursor;
	Size prefix_length = sizeof(prefix) - 1;

	if (application_name == NULL ||
		strncmp(application_name, prefix, prefix_length) != 0)
		return false;
	cursor = application_name + prefix_length;
	if (strlen(cursor) != 32)
		return false;
	for (; *cursor != '\0'; cursor++)
	{
		if (!((*cursor >= '0' && *cursor <= '9') ||
			  (*cursor >= 'a' && *cursor <= 'f')))
			return false;
	}
	strlcpy(trace_id, application_name, trace_id_size);
	return true;
}

static bool
contains_case_insensitive(const char *value, const char *needle)
{
	Size needle_length;
	const char *cursor;

	if (value == NULL || needle == NULL || needle[0] == '\0')
		return false;
	needle_length = strlen(needle);
	for (cursor = value; *cursor != '\0'; cursor++)
	{
		if (pg_strncasecmp(cursor, needle, needle_length) == 0)
			return true;
	}
	return false;
}

static CitracerResultKind
result_kind_for_query(QueryDesc *query_desc)
{
	const char *query_text = query_desc != NULL ? query_desc->sourceText : NULL;

	if (contains_case_insensitive(query_text, "worker_partition_query_result"))
		return CITRACER_RESULT_PARTITION_PRODUCER;
	if (contains_case_insensitive(query_text, "fetch_intermediate_results"))
		return CITRACER_RESULT_INTERMEDIATE_FETCH;
	if (citracer_citus_is_broadcast_read_query(query_text))
		return CITRACER_RESULT_BROADCAST_READ;
	return CITRACER_RESULT_NONE;
}

static void
install_result_receiver(CitracerQueryCaptureState *state)
{
	MemoryContext old_context;
	CitracerDestReceiver *receiver;

	state->result_capture.kind = result_kind_for_query(state->query_desc);
	/* Broadcast reads are measured from files at ExecutorEnd, not from rows. */
	if (state->result_capture.kind == CITRACER_RESULT_NONE ||
		state->result_capture.kind == CITRACER_RESULT_BROADCAST_READ ||
		state->query_desc->dest == NULL)
		return;

	old_context = MemoryContextSwitchTo(state->query_desc->estate->es_query_cxt);
	receiver = palloc0(sizeof(*receiver));
	MemoryContextSwitchTo(old_context);
	receiver->delegate = state->query_desc->dest;
	receiver->capture = &state->result_capture;
	receiver->pub.receiveSlot = citracer_receive_slot;
	receiver->pub.rStartup = citracer_receiver_startup;
	receiver->pub.rShutdown = citracer_receiver_shutdown;
	receiver->pub.rDestroy = citracer_receiver_destroy;
	receiver->pub.mydest = receiver->delegate->mydest;
	state->original_receiver = receiver->delegate;
	state->capture_receiver = &receiver->pub;
	state->query_desc->dest = &receiver->pub;
}

static bool
citracer_receive_slot(TupleTableSlot *slot, DestReceiver *receiver)
{
	CitracerDestReceiver *citracer_receiver = (CitracerDestReceiver *) receiver;

	citracer_receiver->capture->output_row_count++;
	if (citracer_receiver->capture->kind == CITRACER_RESULT_PARTITION_PRODUCER)
		capture_partition_result(slot, citracer_receiver->capture);
	else if (citracer_receiver->capture->kind == CITRACER_RESULT_INTERMEDIATE_FETCH)
		capture_fetch_result(slot, citracer_receiver->capture);
	return citracer_receiver->delegate->receiveSlot(
		slot, citracer_receiver->delegate);
}

static void
citracer_receiver_startup(DestReceiver *receiver, int operation,
						 TupleDesc typeinfo)
{
	CitracerDestReceiver *citracer_receiver = (CitracerDestReceiver *) receiver;

	citracer_receiver->delegate->rStartup(
		citracer_receiver->delegate, operation, typeinfo);
}

static void
citracer_receiver_shutdown(DestReceiver *receiver)
{
	CitracerDestReceiver *citracer_receiver = (CitracerDestReceiver *) receiver;

	citracer_receiver->delegate->rShutdown(citracer_receiver->delegate);
}

static void
citracer_receiver_destroy(DestReceiver *receiver)
{
	CitracerDestReceiver *citracer_receiver = (CitracerDestReceiver *) receiver;

	citracer_receiver->delegate->rDestroy(citracer_receiver->delegate);
}

static void
capture_partition_result(TupleTableSlot *slot, CitracerResultCapture *capture)
{
	TupleDesc descriptor = slot->tts_tupleDescriptor;
	AttrNumber partition_attribute;
	AttrNumber result_id_attribute;
	AttrNumber rows_attribute;
	AttrNumber bytes_attribute;
	Datum partition;
	bool partition_is_null;
	MemoryContext old_context;
	CitracerPartitionResult result;

	if (descriptor == NULL)
		return;
	partition_attribute = result_attribute_number(descriptor, "partition_index", INT4OID);
	result_id_attribute = result_attribute_number(descriptor, "result_id", TEXTOID);
	rows_attribute = result_attribute_number(descriptor, "rows_written", INT8OID);
	bytes_attribute = result_attribute_number(descriptor, "bytes_written", INT8OID);
	/*
	 * Citus 14's distributed producer wrapper returns
	 * (partition_index, <result-id expression>, rows_written). PostgreSQL may
	 * not preserve the expression's display name, so accept column two only
	 * when the complete three-column type contract matches. Do not extend this
	 * to positional integer guessing.
	 */
	if (result_id_attribute == InvalidAttrNumber && descriptor->natts == 3 &&
		TupleDescAttr(descriptor, 0)->atttypid == INT4OID &&
		TupleDescAttr(descriptor, 1)->atttypid == TEXTOID &&
		TupleDescAttr(descriptor, 2)->atttypid == INT8OID)
		result_id_attribute = 2;
	if (partition_attribute == InvalidAttrNumber ||
		rows_attribute == InvalidAttrNumber)
		return;
	partition = slot_getattr(slot, partition_attribute, &partition_is_null);
	if (partition_is_null)
		return;
	MemSet(&result, 0, sizeof(result));
	result.partition_index = DatumGetInt32(partition);
	if (result.partition_index < 0)
		return;

	if (result_id_attribute != InvalidAttrNumber)
	{
		bool is_null;
		Datum value = slot_getattr(slot, result_id_attribute, &is_null);

		if (!is_null)
		{
			old_context = MemoryContextSwitchTo(capture->memory_context);
			result.result_id = TextDatumGetCString(value);
			MemoryContextSwitchTo(old_context);
		}
	}
	if (rows_attribute != InvalidAttrNumber)
	{
		bool is_null;
		Datum value = slot_getattr(slot, rows_attribute, &is_null);
		int64 rows_value = is_null ? -1 : DatumGetInt64(value);

		if (rows_value >= 0)
		{
			result.rows_observed = true;
			result.rows_written = (uint64) rows_value;
		}
	}
	if (bytes_attribute != InvalidAttrNumber)
	{
		bool is_null;
		Datum value = slot_getattr(slot, bytes_attribute, &is_null);
		int64 bytes_value = is_null ? -1 : DatumGetInt64(value);

		if (bytes_value >= 0)
		{
			result.bytes_observed = true;
			result.bytes_written = (uint64) bytes_value;
		}
	}
	if (capture->partition_result_count >= CITRACER_MAX_PARTITION_RESULTS)
	{
		capture->dropped_partition_results++;
		return;
	}
	if (capture->partition_result_count == capture->partition_result_capacity)
	{
		uint32 new_capacity = capture->partition_result_capacity == 0 ?
			64 : capture->partition_result_capacity * 2;

		if (new_capacity > CITRACER_MAX_PARTITION_RESULTS)
			new_capacity = CITRACER_MAX_PARTITION_RESULTS;
		old_context = MemoryContextSwitchTo(capture->memory_context);
		capture->partition_results = capture->partition_results == NULL ?
			palloc(sizeof(CitracerPartitionResult) * new_capacity) :
			repalloc(capture->partition_results,
					 sizeof(CitracerPartitionResult) * new_capacity);
		MemoryContextSwitchTo(old_context);
		capture->partition_result_capacity = new_capacity;
	}
	capture->partition_results[capture->partition_result_count++] = result;
}

static void
capture_fetch_result(TupleTableSlot *slot, CitracerResultCapture *capture)
{
	TupleDesc descriptor = slot->tts_tupleDescriptor;
	AttrNumber bytes_attribute;
	Datum bytes;
	bool is_null;
	int64 bytes_value;

	if (descriptor == NULL)
		return;
	bytes_attribute = result_attribute_number(descriptor, "bytes", INT8OID);
	if (bytes_attribute == InvalidAttrNumber && descriptor->natts == 1 &&
		TupleDescAttr(descriptor, 0)->atttypid == INT8OID)
		bytes_attribute = 1;
	if (bytes_attribute == InvalidAttrNumber)
		return;
	bytes = slot_getattr(slot, bytes_attribute, &is_null);
	if (is_null)
		return;
	bytes_value = DatumGetInt64(bytes);
	if (bytes_value < 0)
		return;
	capture->fetch_bytes_observed = true;
	capture->fetch_bytes += (uint64) bytes_value;
	capture->fetch_bytes_source = "function_result_scalar";
}

static AttrNumber
result_attribute_number(TupleDesc descriptor, const char *name, Oid expected_type)
{
	int index;

	for (index = 0; index < descriptor->natts; index++)
	{
		Form_pg_attribute attribute = TupleDescAttr(descriptor, index);

		if (!attribute->attisdropped && attribute->atttypid == expected_type &&
			strcmp(NameStr(attribute->attname), name) == 0)
			return (AttrNumber) (index + 1);
	}
	return InvalidAttrNumber;
}

static bool
citracer_is_citus_control_statement(QueryDesc *query_desc)
{
	const char *query_text = query_desc != NULL ? query_desc->sourceText : NULL;

	if (query_text == NULL)
		return false;
	return strstr(query_text, "dump_local_wait_edges") != NULL ||
		strstr(query_text, "get_all_active_transactions") != NULL ||
		strstr(query_text, "citus_stat_activity") != NULL ||
		strstr(query_text, "assign_distributed_transaction_id") != NULL ||
		strstr(query_text, "worker_save_query_explain_analyze") != NULL ||
		strstr(query_text, "worker_last_saved_explain_analyze") != NULL;
}

static bool
citracer_is_citus_internal_session(void)
{
	return application_name != NULL &&
		strncmp(application_name, "citus_internal gpid=", 20) == 0;
}

static void
citracer_ExecutorStart(QueryDesc *query_desc, int eflags)
{
	executor_start_depth++;
	PG_TRY();
	{
		citracer_ExecutorStartInner(query_desc, eflags);
	}
	PG_CATCH();
	{
		executor_start_depth--;
		PG_RE_THROW();
	}
	PG_END_TRY();
	executor_start_depth--;
}

static void
citracer_ExecutorStartInner(QueryDesc *query_desc, int eflags)
{
	CitracerEventContext event_context;
	bool capture;

	/* Citus control statements establish the file namespace used by a later fetch. */
	if (citracer_enabled && !IsParallelWorker() &&
		(citracer_node_role == NULL || strcmp(citracer_node_role, "gac") != 0))
		citracer_citus_fetch_observe_query(query_desc);
	capture = citracer_capture_decision(query_desc, &event_context);
	if (capture && event_context.capture_mode == CITRACER_CAPTURE_EXACT_FDW_MARKER)
		event_context.propagation_status =
			citracer_prepare_worker_trace_propagation(event_context.trace_id);

	if (capture && (eflags & EXEC_FLAG_EXPLAIN_ONLY) == 0)
	{
		if (citracer_capture_timing)
			query_desc->instrument_options |= INSTRUMENT_TIMER;
		else
			query_desc->instrument_options |= INSTRUMENT_ROWS;
		if (citracer_capture_buffers)
			query_desc->instrument_options |= INSTRUMENT_BUFFERS;
		if (citracer_capture_wal)
			query_desc->instrument_options |= INSTRUMENT_WAL;
	}

	if (previous_ExecutorStart != NULL)
		previous_ExecutorStart(query_desc, eflags);
	else
		standard_ExecutorStart(query_desc, eflags);

	if (capture && query_desc->totaltime == NULL)
	{
		MemoryContext old_context =
			MemoryContextSwitchTo(query_desc->estate->es_query_cxt);
		query_desc->totaltime = InstrAlloc(1, INSTRUMENT_ALL, false);
		MemoryContextSwitchTo(old_context);
	}
	if (capture)
	{
		CitracerQueryCaptureState *state = remember_capture_state(
			query_desc, nesting_level, &event_context);

		if ((eflags & EXEC_FLAG_EXPLAIN_ONLY) == 0 &&
			query_desc->planstate != NULL)
		{
			citracer_fast_instr_install(query_desc);
			state->fast_instr_installed = true;
		}
		emit_lifecycle_safely(state, "started", NULL);
		citracer_fdw_network_install(query_desc, &state->tcp_capture);
		install_result_receiver(state);
	}
}

static void
citracer_ExecutorRun(QueryDesc *query_desc, ScanDirection direction, uint64 count)
{
	CitracerQueryCaptureState *previous_active = active_capture_state;
	CitracerQueryCaptureState *state = capture_states != NULL ?
		find_capture_state(query_desc) : NULL;
	int segment_index = state != NULL ?
		citracer_executor_segment_start(&state->executor_timing, false) : -1;
	int saved_fast_depth = citracer_fast_instr_stack_depth();

	active_capture_state = state;
	nesting_level++;
	PG_TRY();
	{
		if (previous_ExecutorRun != NULL)
			previous_ExecutorRun(query_desc, direction, count);
		else
			standard_ExecutorRun(query_desc, direction, count);
		if (state != NULL)
			citracer_executor_segment_end(&state->executor_timing, segment_index, false);
	}
	PG_CATCH();
	{
		citracer_fast_instr_restore_stack(saved_fast_depth);
		if (state != NULL)
		{
			citracer_executor_segment_end(&state->executor_timing, segment_index, true);
			emit_lifecycle_safely(state, "aborted",
							 executor_abort_reason("executor_run_error"));
		}
		nesting_level--;
		active_capture_state = previous_active;
		PG_RE_THROW();
	}
	PG_END_TRY();
	nesting_level--;
	active_capture_state = previous_active;
}

static void
citracer_ExecutorFinish(QueryDesc *query_desc)
{
	CitracerQueryCaptureState *previous_active = active_capture_state;
	CitracerQueryCaptureState *state = capture_states != NULL ?
		find_capture_state(query_desc) : NULL;
	int segment_index = state != NULL ?
		citracer_executor_segment_start(&state->executor_timing, true) : -1;
	int saved_fast_depth = citracer_fast_instr_stack_depth();

	active_capture_state = state;
	nesting_level++;
	PG_TRY();
	{
		if (previous_ExecutorFinish != NULL)
			previous_ExecutorFinish(query_desc);
		else
			standard_ExecutorFinish(query_desc);
		if (state != NULL)
			citracer_executor_segment_end(&state->executor_timing, segment_index, false);
	}
	PG_CATCH();
	{
		citracer_fast_instr_restore_stack(saved_fast_depth);
		if (state != NULL)
		{
			citracer_executor_segment_end(&state->executor_timing, segment_index, true);
			emit_lifecycle_safely(state, "aborted",
							 executor_abort_reason("executor_finish_error"));
		}
		nesting_level--;
		active_capture_state = previous_active;
		PG_RE_THROW();
	}
	PG_END_TRY();
	nesting_level--;
	active_capture_state = previous_active;
}

static void
citracer_ExecutorEnd(QueryDesc *query_desc)
{
	executor_end_depth++;
	PG_TRY();
	{
		citracer_ExecutorEndInner(query_desc);
	}
	PG_CATCH();
	{
		executor_end_depth--;
		PG_RE_THROW();
	}
	PG_END_TRY();
	executor_end_depth--;
}

static void
citracer_ExecutorEndInner(QueryDesc *query_desc)
{
	CitracerQueryCaptureState *capture_state = capture_states != NULL ?
		take_capture_state(query_desc) : NULL;

	if (capture_state != NULL && capture_state->capture_receiver != NULL &&
		query_desc->dest == capture_state->capture_receiver)
		query_desc->dest = capture_state->original_receiver;

	if (query_desc->totaltime != NULL && capture_state != NULL)
	{
		MemoryContext old_context = CurrentMemoryContext;

		PG_TRY();
		{
			if (capture_state->fast_instr_installed)
				citracer_fast_instr_finish(query_desc);
			citracer_citus_fetch_complete(query_desc,
										&capture_state->result_capture);
			citracer_citus_broadcast_read_complete(
				query_desc, &capture_state->result_capture);
			citracer_fdw_network_finish(&capture_state->tcp_capture);
			citracer_tcp_capture_finish(&capture_state->tcp_capture);
			citracer_capture_event(query_desc,
								   capture_state->captured_nesting_level,
								   capture_state->backend_statement_sequence,
								   capture_state->parent_sequence_valid,
								   capture_state->parent_backend_statement_sequence,
								   &capture_state->event_context,
								   &capture_state->result_capture,
								   &capture_state->tcp_capture,
								   &capture_state->executor_timing,
								   capture_state->parent_link_status,
								   capture_state->source_sha256);
			capture_state->terminal_event_emitted = true;
		}
		PG_CATCH();
		{
			ErrorData *error_data;

			MemoryContextSwitchTo(old_context);
			error_data = CopyErrorData();
			FlushErrorState();
			ereport(WARNING,
					(errmsg("citracer_pg could not emit a plan event"),
					 errdetail_internal("%s", error_data->message)));
			FreeErrorData(error_data);
			emit_lifecycle_safely(capture_state, "completed", "plan_emit_failed");
		}
		PG_END_TRY();
	}
	if (capture_state != NULL)
		citracer_fdw_network_cleanup(&capture_state->tcp_capture);
	if (previous_ExecutorEnd != NULL)
		previous_ExecutorEnd(query_desc);
	else
		standard_ExecutorEnd(query_desc);
}
