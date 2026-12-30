#include "postgres.h"

#include <ctype.h>
#include <errno.h>

#include "common/cryptohash.h"
#include "common/sha2.h"
#include "commands/explain.h"
#include "commands/explain_format.h"
#include "commands/explain_state.h"
#include "executor/instrument.h"
#include "miscadmin.h"
#include "nodes/execnodes.h"
#include "nodes/plannodes.h"
#include "utils/guc.h"
#include "utils/json.h"
#include "utils/timestamp.h"

#include "citracer_pg.h"

static explain_per_node_hook_type previous_explain_per_node_hook = NULL;
static ExplainState *active_citracer_explain_state = NULL;

static int64 exact_counter_to_int64(double value);
static void citracer_explain_per_node_hook(PlanState *planstate,
										   List *ancestors,
										   const char *relationship,
										   const char *plan_name,
										   ExplainState *es);

static uint64 parse_global_pid(const char *value, bool *found);
static uint64 fdw_cursor_number(const char *source_text, bool *found);
static char *text_sha256(const char *source_text, Size source_length);
static const char *fdw_cursor_body(const char *source_text);
static Size correlation_length(const char *value);
static const char *skip_space(const char *value);
static const char *find_keyword(const char *value, const char *keyword);
static const char *capture_mode_name(CitracerCaptureMode mode);
static const char *propagation_status_name(CitracerTracePropagationStatus status);
static bool enqueue_event_payload(const CitracerEventContext *event_context,
								 StringInfo event,
								 bool *target_transport_failed);
static void append_json_string_field(StringInfo output, const char *name,
									 const char *value, bool comma);
static const char *get_cached_effective_settings(const char **sha256_out,
												 Size *json_len_out);
static void append_result_observation(StringInfo output,
								  const CitracerResultCapture *capture);
static void append_network_observation(StringInfo output,
								   const CitracerTcpCapture *capture);
static double timestamp_to_unix_seconds(TimestampTz value);

void
citracer_capture_event(QueryDesc *query_desc, int current_nesting_level,
					   uint64 current_backend_statement_sequence,
					   bool parent_sequence_valid,
					   uint64 parent_backend_statement_sequence,
					   const CitracerEventContext *event_context,
					   const CitracerResultCapture *result_capture,
					   const CitracerTcpCapture *tcp_capture,
					   const CitracerExecutorTiming *executor_timing,
					   const char *parent_link_status,
					   const char *cached_source_sha256)
{
	ExplainState *explain_state;
	StringInfoData event;
	TimestampTz finished_at;
	TimestampTz started_at;
	double duration_ms;
	bool global_pid_found = false;
	bool global_pid_consistent = true;
	bool cursor_number_found = false;
	uint64 global_pid = 0;
	CitracerCitusIdentity citus_identity;
	const char *global_pid_source = "unavailable";
	uint64 cursor_number = 0;
	int64 query_id = 0;
	const char *source_sha256;
	const char *correlation_sha256;
	const char *settings_sha256 = NULL;
	const char *settings_json;
	Size settings_json_len = 0;
	Size source_length = 0;
	Size corr_length = 0;
	const char *correlation_source;
	const char *statement_kind;
	const char *effective_trace_id = event_context->trace_id;
	bool target_transport_failed = false;

	MemoryContext old_context =
		MemoryContextSwitchTo(query_desc->estate->es_query_cxt);

	InstrEndLoop(query_desc->totaltime);
	duration_ms = query_desc->totaltime->total * 1000.0;
	if (duration_ms < citracer_min_duration_ms)
	{
		MemoryContextSwitchTo(old_context);
		return;
	}

	explain_state = NewExplainState();
	explain_state->analyze = query_desc->instrument_options != 0;
	explain_state->verbose = citracer_verbose;
	explain_state->buffers = explain_state->analyze && citracer_capture_buffers;
	explain_state->wal = explain_state->analyze && citracer_capture_wal;
	explain_state->timing = explain_state->analyze && citracer_capture_timing;
	explain_state->summary = explain_state->analyze;
	explain_state->format = EXPLAIN_FORMAT_JSON;

	ExplainBeginOutput(explain_state);
	ExplainOpenGroup("Query", NULL, true, explain_state);
	if (citracer_include_query_text)
		ExplainQueryText(explain_state, query_desc);
	{
		ExplainState *volatile previous_active_es = active_citracer_explain_state;

		/*
		 * Serialization is reentrant: Citus prints the subplans of a
		 * distributed plan by starting and ending nested executors, whose
		 * ExecutorEnd serializes again. The per-node hook is installed once at
		 * load time, so a nested call only switches the active ExplainState.
		 */
		active_citracer_explain_state = explain_state;
		PG_TRY();
		{
			ExplainPrintPlan(explain_state, query_desc);
		}
		PG_FINALLY();
		{
			active_citracer_explain_state = previous_active_es;
		}
		PG_END_TRY();
	}
	ExplainCloseGroup("Query", NULL, true, explain_state);
	ExplainEndOutput(explain_state);

	if (explain_state->str->len > 0 &&
		explain_state->str->data[explain_state->str->len - 1] == '\n')
		explain_state->str->data[--explain_state->str->len] = '\0';

	finished_at = GetCurrentTimestamp();
	started_at = finished_at - (TimestampTz) (duration_ms * 1000.0);
	if (query_desc->plannedstmt != NULL)
		query_id = query_desc->plannedstmt->queryId;
	global_pid = parse_global_pid(application_name, &global_pid_found);
	citracer_citus_identity(&citus_identity);
	if (global_pid_found)
	{
		global_pid_source = "citus_internal_application_name";
		if (citus_identity.available && citus_identity.global_pid != global_pid)
			global_pid_consistent = false;
	}
	else if (citus_identity.available)
	{
		global_pid = citus_identity.global_pid;
		global_pid_found = true;
		global_pid_source = citus_identity.source;
	}
	cursor_number = fdw_cursor_number(query_desc->sourceText, &cursor_number_found);
	correlation_source = fdw_cursor_body(query_desc->sourceText);
	statement_kind = correlation_source != query_desc->sourceText ?
		"fdw_cursor" : "statement";
	if (query_desc->sourceText != NULL)
		source_length = strlen(query_desc->sourceText);
	source_sha256 = cached_source_sha256 != NULL ? cached_source_sha256 :
		(query_desc->sourceText != NULL ?
		 text_sha256(query_desc->sourceText, source_length) : NULL);
	if (correlation_source != NULL)
	{
		corr_length = correlation_length(correlation_source);
		if (correlation_source == query_desc->sourceText &&
			corr_length == source_length)
			correlation_sha256 = source_sha256;
		else
			correlation_sha256 = text_sha256(correlation_source, corr_length);
	}
	else
		correlation_sha256 = NULL;
	settings_json = get_cached_effective_settings(&settings_sha256, &settings_json_len);
	initStringInfo(&event);
	enlargeStringInfo(&event, explain_state->str->len + (int) settings_json_len + 4096);
	appendStringInfoChar(&event, '{');
	appendStringInfoString(&event, "\"schema_version\":9,");
	append_json_string_field(&event, "source", "postgres_executor_hook", true);
	append_json_string_field(&event, "node_id", citracer_node_id, true);
	append_json_string_field(&event, "node_role", citracer_node_role, true);
	append_json_string_field(&event, "logical_region", citracer_logical_region, true);
	append_json_string_field(&event, "trace_id", effective_trace_id, true);
	append_json_string_field(&event, "capture_mode",
							 capture_mode_name(event_context->capture_mode), true);
	append_json_string_field(&event, "trace_propagation_status",
							 propagation_status_name(event_context->propagation_status), true);
	append_json_string_field(&event, "capture_window_id",
							 event_context->window_active ?
							 event_context->capture_window_id : NULL, true);
	appendStringInfo(&event, "\"capture_window_generation\":" UINT64_FORMAT ",",
					 event_context->capture_window_generation);
	append_json_string_field(&event, "application_name", application_name, true);
	append_json_string_field(&event, "source_text_sha256", source_sha256, true);
	append_json_string_field(&event, "correlation_text_sha256", correlation_sha256, true);
	append_json_string_field(&event, "statement_kind", statement_kind, true);
	if (cursor_number_found)
		appendStringInfo(&event, "\"fdw_cursor_number\":" UINT64_FORMAT ",",
						 cursor_number);
	else
		appendStringInfoString(&event, "\"fdw_cursor_number\":null,");
	appendStringInfo(&event, "\"database_oid\":%u,", MyDatabaseId);
	appendStringInfo(&event, "\"user_oid\":%u,", GetUserId());
	appendStringInfo(&event, "\"backend_pid\":%d,", MyProcPid);
	appendStringInfo(&event, "\"backend_started_at_unix\":%.6f,",
					 timestamp_to_unix_seconds(MyStartTimestamp));
	appendStringInfo(&event, "\"query_id\":" INT64_FORMAT ",", query_id);
	if (global_pid_found)
		appendStringInfo(&event, "\"global_pid\":" UINT64_FORMAT ",", global_pid);
	else
		appendStringInfoString(&event, "\"global_pid\":null,");
	append_json_string_field(&event, "global_pid_source", global_pid_source, true);
	if (citus_identity.available)
		appendStringInfo(&event, "\"citus_backend_global_pid\":" UINT64_FORMAT ",",
						 citus_identity.global_pid);
	else
		appendStringInfoString(&event, "\"citus_backend_global_pid\":null,");
	if (global_pid_found && citus_identity.available)
		appendStringInfo(&event, "\"global_pid_consistent\":%s,",
						 global_pid_consistent ? "true" : "false");
	else
		appendStringInfoString(&event, "\"global_pid_consistent\":null,");
	appendStringInfo(&event, "\"nesting_level\":%d,", current_nesting_level);
	appendStringInfo(&event, "\"backend_statement_sequence\":" UINT64_FORMAT ",",
					 current_backend_statement_sequence);
	if (parent_sequence_valid)
		appendStringInfo(&event, "\"parent_backend_statement_sequence\":" UINT64_FORMAT ",",
						 parent_backend_statement_sequence);
	else
		appendStringInfoString(&event, "\"parent_backend_statement_sequence\":null,");
	appendStringInfo(&event, "\"started_at_unix\":%.6f,",
					 timestamp_to_unix_seconds(started_at));
	appendStringInfo(&event, "\"finished_at_unix\":%.6f,",
					 timestamp_to_unix_seconds(finished_at));
	appendStringInfo(&event, "\"duration_ms\":%.6f,", duration_ms);
	append_json_string_field(&event, "parent_link_status", parent_link_status, true);
	appendStringInfoString(&event, "\"executor_timing\":");
	citracer_executor_timing_json(&event, executor_timing, true);
	appendStringInfoChar(&event, ',');
	appendStringInfo(&event,
					 "\"instrumentation\":{"
					 "\"rows\":true,\"timing\":%s,\"buffers\":%s,\"wal\":%s},",
					 citracer_capture_timing ? "true" : "false",
					 citracer_capture_buffers ? "true" : "false",
					 citracer_capture_wal ? "true" : "false");
	append_json_string_field(&event, "settings_snapshot_id", settings_sha256, true);
	appendStringInfoString(&event, "\"effective_settings\":");
	appendBinaryStringInfo(&event, settings_json, (int) settings_json_len);
	appendStringInfoChar(&event, ',');
	appendStringInfoString(&event, "\"result_observation\":");
	append_result_observation(&event, result_capture);
	appendStringInfoChar(&event, ',');
	appendStringInfoString(&event, "\"network_observation\":");
	append_network_observation(&event, tcp_capture);
	appendStringInfoChar(&event, ',');
	appendStringInfoString(&event, "\"status\":\"completed\",");
	append_json_string_field(&event, "plan_format", "postgres_explain_json", true);
	appendStringInfoString(&event, "\"plan_payload\":");
	escape_json(&event, explain_state->str->data);
	appendStringInfoString(&event, "}\n");

	if (event.len > citracer_max_plan_bytes)
	{
		citracer_queue_record_oversize_drop();
		ereport(WARNING,
				(errmsg("citracer_pg plan event exceeds citracer.max_plan_bytes"),
				 errdetail("Event size is %d bytes; configured maximum is %d bytes.",
						   event.len, citracer_max_plan_bytes)));
	}
	else if (!enqueue_event_payload(event_context, &event,
								  &target_transport_failed) &&
			 target_transport_failed)
		ereport(WARNING,
				(errmsg("citracer_pg could not enqueue an exact target event"),
				 errdetail("The bounded enqueue timeout is %d ms; queue loss counters "
						   "make the capture fail closed.",
						   citracer_target_enqueue_timeout_ms)));

	MemoryContextSwitchTo(old_context);
}

void
citracer_capture_lifecycle_event(QueryDesc *query_desc, int current_nesting_level,
								 uint64 current_backend_statement_sequence,
								 bool parent_sequence_valid,
								 uint64 parent_backend_statement_sequence,
								 const CitracerEventContext *event_context,
								 TimestampTz started_at,
								 const char *status,
								 const char *reason,
								 const CitracerExecutorTiming *executor_timing,
								 const char *parent_link_status,
								 const char *cached_source_sha256)
{
	StringInfoData event;
	TimestampTz observed_at = GetCurrentTimestamp();
	bool global_pid_found = false;
	uint64 global_pid = parse_global_pid(application_name, &global_pid_found);
	CitracerCitusIdentity citus_identity;
	const char *source_sha256 = cached_source_sha256;
	int64 query_id = 0;

	citracer_citus_identity(&citus_identity);
	if (!global_pid_found && citus_identity.available)
	{
		global_pid = citus_identity.global_pid;
		global_pid_found = true;
	}
	if (query_desc != NULL && query_desc->plannedstmt != NULL)
		query_id = query_desc->plannedstmt->queryId;
	if (source_sha256 == NULL && query_desc != NULL && query_desc->sourceText != NULL)
		source_sha256 = text_sha256(query_desc->sourceText,
								 strlen(query_desc->sourceText));

	initStringInfo(&event);
	appendStringInfoString(&event,
		"{\"schema_version\":2,\"source\":\"postgres_executor_lifecycle\",");
	append_json_string_field(&event, "node_id", citracer_node_id, true);
	append_json_string_field(&event, "node_role", citracer_node_role, true);
	append_json_string_field(&event, "logical_region", citracer_logical_region, true);
	append_json_string_field(&event, "trace_id", event_context->trace_id, true);
	append_json_string_field(&event, "capture_mode",
							 capture_mode_name(event_context->capture_mode), true);
	append_json_string_field(&event, "capture_window_id",
							 event_context->window_active ?
							 event_context->capture_window_id : NULL, true);
	appendStringInfo(&event, "\"capture_window_generation\":" UINT64_FORMAT ",",
					 event_context->capture_window_generation);
	append_json_string_field(&event, "application_name", application_name, true);
	append_json_string_field(&event, "source_text_sha256", source_sha256, true);
	appendStringInfo(&event, "\"database_oid\":%u,\"user_oid\":%u,",
					 MyDatabaseId, GetUserId());
	appendStringInfo(&event, "\"backend_pid\":%d,\"query_id\":" INT64_FORMAT ",",
					 MyProcPid, query_id);
	appendStringInfo(&event, "\"backend_started_at_unix\":%.6f,",
					 timestamp_to_unix_seconds(MyStartTimestamp));
	append_json_string_field(&event, "parent_link_status", parent_link_status, true);
	appendStringInfoString(&event, "\"executor_timing\":");
	citracer_executor_timing_json(&event, executor_timing,
								 strcmp(status, "completed") == 0);
	appendStringInfoChar(&event, ',');
	if (global_pid_found)
		appendStringInfo(&event, "\"global_pid\":" UINT64_FORMAT ",", global_pid);
	else
		appendStringInfoString(&event, "\"global_pid\":null,");
	appendStringInfo(&event, "\"nesting_level\":%d,", current_nesting_level);
	appendStringInfo(&event, "\"backend_statement_sequence\":" UINT64_FORMAT ",",
					 current_backend_statement_sequence);
	if (parent_sequence_valid)
		appendStringInfo(&event,
			"\"parent_backend_statement_sequence\":" UINT64_FORMAT ",",
			parent_backend_statement_sequence);
	else
		appendStringInfoString(&event,
			"\"parent_backend_statement_sequence\":null,");
	appendStringInfo(&event, "\"started_at_unix\":%.6f,\"observed_at_unix\":%.6f,",
					 timestamp_to_unix_seconds(started_at),
					 timestamp_to_unix_seconds(observed_at));
	append_json_string_field(&event, "status", status, true);
	append_json_string_field(&event, "reason", reason, false);
	appendStringInfoString(&event, "}\n");
	(void) enqueue_event_payload(event_context, &event, NULL);
}

static bool
enqueue_event_payload(const CitracerEventContext *event_context, StringInfo event,
					  bool *target_transport_failed)
{
	bool enqueued;

	if (target_transport_failed != NULL)
		*target_transport_failed = false;
	if (event_context->window_active &&
		!citracer_capture_window_admit_event(
			event_context->capture_window_generation, event->len))
		return false;
	/* Keep the exact identity and window budget even when waiting is disabled.
	 * The immediate path accounts for full-queue drops without logging per row. */
	if (event_context->capture_mode == CITRACER_CAPTURE_CANDIDATE_WINDOW ||
		citracer_target_enqueue_timeout_ms == 0)
		return citracer_enqueue_event(event->data, event->len);
	enqueued = citracer_enqueue_target_event(event->data, event->len,
									 citracer_target_enqueue_timeout_ms);
	if (!enqueued && target_transport_failed != NULL)
		*target_transport_failed = true;
	return enqueued;
}

static const char *
capture_mode_name(CitracerCaptureMode mode)
{
	switch (mode)
	{
		case CITRACER_CAPTURE_EXACT_SESSION:
			return "exact_session";
		case CITRACER_CAPTURE_EXACT_FDW_MARKER:
			return "exact_fdw_marker";
		case CITRACER_CAPTURE_EXACT_PROPAGATED:
			return "exact_propagated";
		case CITRACER_CAPTURE_CANDIDATE_WINDOW:
			return "candidate_window";
		case CITRACER_CAPTURE_NONE:
		default:
			return "none";
	}
}

static const char *
propagation_status_name(CitracerTracePropagationStatus status)
{
	switch (status)
	{
		case CITRACER_PROPAGATION_APPLIED:
			return "applied";
		case CITRACER_PROPAGATION_DISABLED:
			return "disabled";
		case CITRACER_PROPAGATION_UNSUPPORTED:
			return "unsupported";
		case CITRACER_PROPAGATION_NOT_IN_TRANSACTION:
			return "not_in_transaction";
		case CITRACER_PROPAGATION_NOT_APPLICABLE:
		default:
			return "not_applicable";
	}
}

static void
append_network_observation(StringInfo output, const CitracerTcpCapture *capture)
{
	uint32 index;
	uint64 total_received = 0;
	uint64 total_acked = 0;
	uint64 branch_received = 0;
	const char *coverage_status;

	if (capture == NULL || !capture->enabled)
	{
		appendStringInfoString(output, "null");
		return;
	}
	appendStringInfoChar(output, '{');
	append_json_string_field(output, "kind", "linux_tcp_info_query_delta", true);
	append_json_string_field(output, "measurement_kind", "observed", true);
	append_json_string_field(output, "byte_semantics",
		"tcp_application_stream_bytes_including_postgresql_protocol_and_tls_framing_excluding_ip_tcp_headers",
		true);
	append_json_string_field(output, "attribution",
		"gac_query_socket_totals_with_postgres_fdw_branch_fetch_deltas", true);
	if (!capture->supported)
	{
		append_json_string_field(output, "availability", "unsupported", true);
		append_json_string_field(output, "reason_code", "tcp_info_requires_linux", true);
		appendStringInfoString(output, "\"coverage\":{\"status\":\"unavailable\"},");
		appendStringInfoString(output, "\"total_bytes_received\":null,");
		appendStringInfoString(output, "\"total_bytes_acked\":null,");
		appendStringInfoString(output,
			"\"endpoints\":[],\"fdw_branches\":[],"
			"\"reconciliation\":{\"branch_bytes_received\":null,"
			"\"unattributed_bytes_received\":null,"
			"\"branch_overage_bytes_received\":null}}");
		return;
	}
	for (index = 0; index < capture->delta_count; index++)
	{
		total_received += capture->deltas[index].bytes_received;
		total_acked += capture->deltas[index].bytes_acked;
	}
	if (capture->delta_count > 0)
	{
		append_json_string_field(output, "availability", "observed", true);
		append_json_string_field(output, "reason_code", NULL, true);
	}
	else
	{
		append_json_string_field(output, "availability", "missing", true);
		append_json_string_field(output, "reason_code",
			"no_matching_remote_socket_delta_observed", true);
	}
	coverage_status = capture->baseline_complete && capture->final_complete &&
		capture->closed_before_final_sample == 0 && capture->dropped_branches == 0
		? "complete" : "partial";
	appendStringInfo(output,
		"\"coverage\":{\"status\":\"%s\",\"baseline_socket_count\":%u,"
		"\"final_socket_count\":%u,\"measured_socket_count\":%u,"
		"\"closed_before_final_sample\":%u,\"dropped_socket_count\":%u,"
		"\"sample_error_count\":%u,\"dropped_branch_count\":%u},",
		coverage_status, capture->baseline_count, capture->final_count,
		capture->delta_count, capture->closed_before_final_sample,
		capture->dropped_baseline_sockets + capture->dropped_final_sockets,
		capture->sample_error_count, capture->dropped_branches);
	appendStringInfo(output, "\"total_bytes_received\":" UINT64_FORMAT ",",
		total_received);
	appendStringInfo(output, "\"total_bytes_acked\":" UINT64_FORMAT ",",
		total_acked);
	appendStringInfoString(output, "\"endpoints\":[");
	for (index = 0; index < capture->delta_count; index++)
	{
		const CitracerTcpSocketDelta *delta = &capture->deltas[index];

		if (index > 0)
			appendStringInfoChar(output, ',');
		appendStringInfoChar(output, '{');
		if (delta->socket.cookie_observed)
			appendStringInfo(output, "\"socket_cookie\":" UINT64_FORMAT ",",
				delta->socket.socket_cookie);
		else
			appendStringInfoString(output, "\"socket_cookie\":null,");
		append_json_string_field(output, "local_address",
			delta->socket.local_address, true);
		appendStringInfo(output, "\"local_port\":%u,", delta->socket.local_port);
		append_json_string_field(output, "remote_address",
			delta->socket.remote_address, true);
		appendStringInfo(output, "\"remote_port\":%u,", delta->socket.remote_port);
		appendStringInfo(output, "\"opened_during_query\":%s,",
			delta->opened_during_query ? "true" : "false");
		appendStringInfo(output, "\"bytes_received\":" UINT64_FORMAT ",",
			delta->bytes_received);
		appendStringInfo(output, "\"bytes_acked\":" UINT64_FORMAT,
			delta->bytes_acked);
		appendStringInfoChar(output, '}');
	}
	appendStringInfoString(output, "],\"fdw_branches\":[");
	for (index = 0; index < capture->branch_count; index++)
	{
		const CitracerFdwBranchObservation *branch = &capture->branches[index];
		bool observed = branch->fetch_batch_count > 0 && branch->socket.valid;
		const char *branch_coverage = branch->coverage_complete &&
			branch->sample_error_count == 0 ? "complete" : "partial";

		if (index > 0)
			appendStringInfoChar(output, ',');
		branch_received += branch->bytes_received;
		appendStringInfoChar(output, '{');
		append_json_string_field(output, "branch_id", branch->branch_id, true);
		appendStringInfo(output, "\"server_oid\":%u,", branch->server_oid);
		if (branch->cursor_number > 0)
			appendStringInfo(output, "\"cursor_number\":%u,",
				branch->cursor_number);
		else
			appendStringInfoString(output, "\"cursor_number\":null,");
		appendStringInfo(output, "\"async_capable\":%s,",
			branch->async_capable ? "true" : "false");
		appendStringInfo(output, "\"fetch_size\":%d,", branch->fetch_size);
		appendStringInfo(output, "\"fetch_batch_count\":%u,",
			branch->fetch_batch_count);
		appendStringInfo(output, "\"fetched_rows\":" UINT64_FORMAT ",",
			branch->fetched_rows);
		appendStringInfo(output, "\"rescan_count\":%u,", branch->rescan_count);
		appendStringInfo(output, "\"local_rescan_count\":%u,",
			branch->local_rescan_count);
		appendStringInfo(output, "\"async_handoff_count\":%u,",
			branch->async_handoff_count);
		append_json_string_field(output, "availability",
			observed ? "observed" : "missing", true);
		append_json_string_field(output, "reason_code",
			observed ? NULL : "fdw_branch_not_executed_or_no_fetch_observed", true);
		appendStringInfo(output,
			"\"coverage\":{\"status\":\"%s\",\"sample_error_count\":%u,"
			"\"async_handoff_count\":%u},",
			branch_coverage, branch->sample_error_count,
			branch->async_handoff_count);
		if (branch->socket.cookie_observed)
			appendStringInfo(output, "\"socket_cookie\":" UINT64_FORMAT ",",
				branch->socket.socket_cookie);
		else
			appendStringInfoString(output, "\"socket_cookie\":null,");
		append_json_string_field(output, "local_address",
			branch->socket.local_address, true);
		appendStringInfo(output, "\"local_port\":%u,", branch->socket.local_port);
		append_json_string_field(output, "remote_address",
			branch->socket.remote_address, true);
		appendStringInfo(output, "\"remote_port\":%u,", branch->socket.remote_port);
		appendStringInfo(output, "\"bytes_received\":" UINT64_FORMAT,
			branch->bytes_received);
		appendStringInfoChar(output, '}');
	}
	{
		uint32 socket_overage_count = 0;
		uint64 socket_overage_bytes = 0;
		uint32 delta_index;

		for (delta_index = 0; delta_index < capture->delta_count; delta_index++)
		{
			const CitracerTcpSocketDelta *delta = &capture->deltas[delta_index];
			uint64 socket_branch_bytes = 0;
			uint32 branch_index;

			for (branch_index = 0; branch_index < capture->branch_count; branch_index++)
			{
				const CitracerFdwBranchObservation *branch = &capture->branches[branch_index];
				bool same_socket = false;

				if (!(branch->fetch_batch_count > 0 && branch->socket.valid))
					continue;
				if (delta->socket.cookie_observed && branch->socket.cookie_observed)
					same_socket = (delta->socket.socket_cookie == branch->socket.socket_cookie);
				else if (!delta->socket.cookie_observed && !branch->socket.cookie_observed)
					same_socket = (delta->socket.local_port == branch->socket.local_port &&
								   delta->socket.remote_port == branch->socket.remote_port &&
								   strcmp(delta->socket.local_address, branch->socket.local_address) == 0 &&
								   strcmp(delta->socket.remote_address, branch->socket.remote_address) == 0);
				if (same_socket)
					socket_branch_bytes += branch->bytes_received;
			}
			if (socket_branch_bytes > delta->bytes_received)
			{
				socket_overage_count++;
				socket_overage_bytes += (socket_branch_bytes - delta->bytes_received);
			}
		}
		appendStringInfoString(output, "],\"reconciliation\":{");
		appendStringInfo(output, "\"branch_bytes_received\":" UINT64_FORMAT ",",
			branch_received);
		appendStringInfo(output, "\"unattributed_bytes_received\":" UINT64_FORMAT ",",
			total_received > branch_received ? total_received - branch_received : 0);
		appendStringInfo(output, "\"branch_overage_bytes_received\":" UINT64_FORMAT ",",
			branch_received > total_received ? branch_received - total_received : 0);
		appendStringInfo(output, "\"socket_overage_count\":%u,",
			socket_overage_count);
		appendStringInfo(output, "\"socket_overage_bytes_received\":" UINT64_FORMAT "}}",
			socket_overage_bytes);
	}
}

static void
append_broadcast_read_observation(StringInfo output,
								  const CitracerResultCapture *capture)
{
	uint32 index;
	uint32 observed = 0;
	const char *availability;
	const char *reason = NULL;

	for (index = 0; index < capture->broadcast_result_count; index++)
		if (capture->broadcast_results[index].bytes_observed)
			observed++;
	if (!capture->broadcast_transaction_observed)
		reason = "distributed_transaction_identity_unobserved";
	else if (capture->broadcast_result_id_unparsed ||
			 capture->broadcast_result_count == 0)
		reason = "result_id_unparsed";
	else if (capture->broadcast_dropped_result_count > 0)
		reason = "result_reference_limit_exceeded";
	else if (observed < capture->broadcast_result_count)
		reason = "result_file_missing";
	if (observed == 0)
		availability = "missing";
	else if (reason != NULL)
		availability = "partial";
	else
		availability = "observed";

	append_json_string_field(output, "kind", "citus_broadcast_read", true);
	append_json_string_field(output, "measurement_kind", "observed", true);
	append_json_string_field(output, "byte_semantics",
		"citus_broadcast_result_file_bytes_at_reader", true);
	append_json_string_field(output, "bytes_source",
		"target_intermediate_file_stat", true);
	append_json_string_field(output, "bytes_availability", availability, true);
	append_json_string_field(output, "reason_code", reason, true);
	if (capture->broadcast_transaction_observed)
	{
		appendStringInfo(output, "\"initiator_node_identifier\":%u,",
			capture->broadcast_initiator_node_identifier);
		appendStringInfo(output, "\"transaction_number\":" UINT64_FORMAT ",",
			capture->broadcast_transaction_number);
	}
	else
		appendStringInfoString(output,
			"\"initiator_node_identifier\":null,\"transaction_number\":null,");
	appendStringInfo(output, "\"dropped_result_count\":%u,",
		capture->broadcast_dropped_result_count);
	appendStringInfoString(output, "\"results\":[");
	for (index = 0; index < capture->broadcast_result_count; index++)
	{
		const CitracerBroadcastReadResult *item =
			&capture->broadcast_results[index];

		if (index > 0)
			appendStringInfoChar(output, ',');
		appendStringInfoChar(output, '{');
		append_json_string_field(output, "result_id", item->result_id, true);
		if (item->bytes_observed)
			appendStringInfo(output, "\"file_bytes\":" UINT64_FORMAT,
				item->file_bytes);
		else
			appendStringInfoString(output, "\"file_bytes\":null");
		appendStringInfoChar(output, '}');
	}
	appendStringInfoChar(output, ']');
}

static void
append_result_observation(StringInfo output, const CitracerResultCapture *capture)
{
	uint32 index;

	if (capture == NULL || capture->kind == CITRACER_RESULT_NONE)
	{
		appendStringInfoString(output, "null");
		return;
	}
	appendStringInfoChar(output, '{');
	if (capture->kind == CITRACER_RESULT_PARTITION_PRODUCER)
	{
		bool all_bytes_observed = capture->partition_result_count > 0;

		for (index = 0; index < capture->partition_result_count; index++)
			all_bytes_observed = all_bytes_observed &&
				capture->partition_results[index].bytes_observed;
		append_json_string_field(output, "kind", "citus_partition_producer", true);
		append_json_string_field(output, "measurement_kind", "observed", true);
		append_json_string_field(output, "byte_semantics",
			"citus_intermediate_file_bytes_when_exposed", true);
		append_json_string_field(output, "bytes_availability",
			all_bytes_observed ? "observed" : "missing", true);
		appendStringInfo(output, "\"output_row_count\":" UINT64_FORMAT ",",
			capture->output_row_count);
		appendStringInfo(output, "\"dropped_partition_results\":" UINT64_FORMAT ",",
			capture->dropped_partition_results);
		appendStringInfoString(output, "\"partitions\":[");
		for (index = 0; index < capture->partition_result_count; index++)
		{
			const CitracerPartitionResult *item = &capture->partition_results[index];

			if (index > 0)
				appendStringInfoChar(output, ',');
			appendStringInfo(output, "{\"partition_index\":%d,",
				item->partition_index);
			append_json_string_field(output, "result_id", item->result_id, true);
			if (item->rows_observed)
				appendStringInfo(output, "\"rows_written\":" UINT64_FORMAT ",",
					item->rows_written);
			else
				appendStringInfoString(output, "\"rows_written\":null,");
			if (item->bytes_observed)
				appendStringInfo(output, "\"bytes_written\":" UINT64_FORMAT,
					item->bytes_written);
			else
				appendStringInfoString(output, "\"bytes_written\":null");
			appendStringInfoChar(output, '}');
		}
		appendStringInfoString(output, "]");
	}
	else if (capture->kind == CITRACER_RESULT_BROADCAST_READ)
		append_broadcast_read_observation(output, capture);
	else
	{
		append_json_string_field(output, "kind", "citus_intermediate_fetch", true);
		append_json_string_field(output, "measurement_kind", "observed", true);
		append_json_string_field(output, "byte_semantics",
			"citus_fetch_batch_materialized_bytes", true);
		appendStringInfo(output, "\"output_row_count\":" UINT64_FORMAT ",",
			capture->output_row_count);
		if (capture->fetch_bytes_observed)
			appendStringInfo(output, "\"batch_bytes\":" UINT64_FORMAT ",",
				capture->fetch_bytes);
		else
			appendStringInfoString(output, "\"batch_bytes\":null,");
		append_json_string_field(output, "batch_bytes_source",
			capture->fetch_bytes_source, true);
		appendStringInfo(output, "\"result_id_count\":%u,",
			capture->fetch_result_id_count);
		appendStringInfo(output, "\"missing_result_file_count\":%u",
			capture->fetch_missing_result_file_count);
	}
	appendStringInfoChar(output, '}');
}

char *
citracer_text_sha256(const char *source_text, Size source_length)
{
	return text_sha256(source_text, source_length);
}

static char *
text_sha256(const char *source_text, Size source_length)
{
	static const char hexadecimal[] = "0123456789abcdef";
	pg_cryptohash_ctx *context;
	uint8 digest[PG_SHA256_DIGEST_LENGTH];
	char *encoded;
	int index;

	if (source_text == NULL)
		return NULL;
	context = pg_cryptohash_create(PG_SHA256);
	if (context == NULL)
		return NULL;
	if (pg_cryptohash_init(context) < 0 ||
		 pg_cryptohash_update(context, (const uint8 *) source_text,
							 source_length) < 0 ||
		pg_cryptohash_final(context, digest, sizeof(digest)) < 0)
	{
		pg_cryptohash_free(context);
		return NULL;
	}
	pg_cryptohash_free(context);

	encoded = palloc(PG_SHA256_DIGEST_STRING_LENGTH);
	for (index = 0; index < PG_SHA256_DIGEST_LENGTH; index++)
	{
		encoded[index * 2] = hexadecimal[digest[index] >> 4];
		encoded[index * 2 + 1] = hexadecimal[digest[index] & 0x0f];
	}
	encoded[PG_SHA256_DIGEST_LENGTH * 2] = '\0';
	return encoded;
}

static const char *
fdw_cursor_body(const char *source_text)
{
	const char *cursor_keyword;
	const char *for_keyword;
	const char *value = skip_space(source_text);

	if (value == NULL || pg_strncasecmp(value, "DECLARE", 7) != 0 ||
		(value[7] != '\0' && !isspace((unsigned char) value[7])))
		return source_text;
	cursor_keyword = find_keyword(value + 7, "CURSOR");
	if (cursor_keyword == NULL)
		return source_text;
	for_keyword = find_keyword(cursor_keyword + 6, "FOR");
	if (for_keyword == NULL)
		return source_text;
	return skip_space(for_keyword + 3);
}

static uint64
fdw_cursor_number(const char *source_text, bool *found)
{
	const char *value = skip_space(source_text);
	const char *cursor_name;
	char *end = NULL;
	unsigned long long parsed;
	bool quoted = false;

	*found = false;
	if (value == NULL || pg_strncasecmp(value, "DECLARE", 7) != 0 ||
		(value[7] != '\0' && !isspace((unsigned char) value[7])))
		return 0;
	cursor_name = skip_space(value + 7);
	if (cursor_name == NULL)
		return 0;
	if (*cursor_name == '"')
	{
		quoted = true;
		cursor_name++;
	}
	if (*cursor_name != 'c' && *cursor_name != 'C')
		return 0;
	errno = 0;
	parsed = strtoull(cursor_name + 1, &end, 10);
	if (errno != 0 || end == cursor_name + 1 || parsed == 0)
		return 0;
	if (quoted)
	{
		if (*end != '"')
			return 0;
		end++;
	}
	if (*end != '\0' && !isspace((unsigned char) *end))
		return 0;
	*found = true;
	return (uint64) parsed;
}

static Size
correlation_length(const char *value)
{
	Size length;

	if (value == NULL)
		return 0;
	length = strlen(value);
	while (length > 0 && isspace((unsigned char) value[length - 1]))
		length--;
	if (length > 0 && value[length - 1] == ';')
	{
		length--;
		while (length > 0 && isspace((unsigned char) value[length - 1]))
			length--;
	}
	return length;
}

static const char *
skip_space(const char *value)
{
	if (value == NULL)
		return NULL;
	while (*value != '\0' && isspace((unsigned char) *value))
		value++;
	return value;
}

static const char *
find_keyword(const char *value, const char *keyword)
{
	Size keyword_length = strlen(keyword);
	const char *cursor;

	for (cursor = value; cursor != NULL && *cursor != '\0'; cursor++)
	{
		bool left_boundary = cursor == value ||
			isspace((unsigned char) cursor[-1]);
		bool right_boundary;

		if (!left_boundary || pg_strncasecmp(cursor, keyword, keyword_length) != 0)
			continue;
		right_boundary = cursor[keyword_length] == '\0' ||
			isspace((unsigned char) cursor[keyword_length]);
		if (right_boundary)
			return cursor;
	}
	return NULL;
}

static uint64
parse_global_pid(const char *value, bool *found)
{
	const char *prefix = "citus_internal gpid=";
	char *end = NULL;
	unsigned long long parsed;

	*found = false;
	if (value == NULL || strncmp(value, prefix, strlen(prefix)) != 0)
		return 0;
	errno = 0;
	parsed = strtoull(value + strlen(prefix), &end, 10);
	if (errno != 0 || end == value + strlen(prefix) || *end != '\0')
		return 0;
	*found = true;
	return (uint64) parsed;
}

static void
append_json_string_field(StringInfo output, const char *name, const char *value,
						 bool comma)
{
	escape_json(output, name);
	appendStringInfoChar(output, ':');
	if (value == NULL || value[0] == '\0')
		appendStringInfoString(output, "null");
	else
		escape_json(output, value);
	if (comma)
		appendStringInfoChar(output, ',');
}

static const char *
get_cached_effective_settings(const char **sha256_out, Size *json_len_out)
{
	static const char *setting_names[] = {
		"block_size",
		"citracer.capture_buffers",
		"citracer.capture_timing",
		"citracer.capture_executor_segments",
		"citracer.include_query_text",
		"citracer.verbose",
		"work_mem",
		"hash_mem_multiplier",
		"temp_file_limit",
		"max_parallel_workers_per_gather",
		"jit",
		"track_io_timing",
		"enable_async_append",
		"enable_parallel_append",
		"enable_hashagg",
		"enable_hashjoin",
		"enable_mergejoin",
		"enable_nestloop",
		"enable_partitionwise_aggregate",
		"enable_partitionwise_join",
		"citus.max_adaptive_executor_pool_size",
		"citus.max_shared_pool_size",
		"citus.local_shared_pool_size",
		"citus.task_executor_type"
	};
	static bool cache_valid = false;
	static char *cached_values[lengthof(setting_names)];
	static char *cached_json = NULL;
	static Size cached_json_len = 0;
	static char cached_sha256[PG_SHA256_DIGEST_STRING_LENGTH];
	Size index;

	/* Numeric GUCs can share GetConfigOption's formatting buffer. Compare
	 * or copy each result before asking PostgreSQL for the next value. */
	for (index = 0; cache_valid && index < lengthof(setting_names); index++)
	{
		const char *val = GetConfigOption(setting_names[index], true, false);
		const char *prev = cached_values[index];

		if ((val == NULL) != (prev == NULL) ||
			(val != NULL && strcmp(val, prev) != 0))
			cache_valid = false;
	}

	if (!cache_valid)
	{
		StringInfoData buf;
		bool first = true;
		bool values_saved = true;
		char *sha;
		char *copy;

		initStringInfo(&buf);
		appendStringInfoChar(&buf, '{');
		for (index = 0; index < lengthof(setting_names); index++)
		{
			const char *value = GetConfigOption(setting_names[index], true, false);

			free(cached_values[index]);
			cached_values[index] = value != NULL ? strdup(value) : NULL;
			if (value == NULL)
				continue;
			if (cached_values[index] == NULL)
				values_saved = false;
			if (!first)
				appendStringInfoChar(&buf, ',');
			first = false;
			escape_json(&buf, setting_names[index]);
			appendStringInfoString(&buf, ":{");
			append_json_string_field(&buf, "value", value, true);
			append_json_string_field(&buf, "capture_scope", "target_backend", false);
			appendStringInfoChar(&buf, '}');
		}
		appendStringInfoChar(&buf, '}');

		sha = text_sha256(buf.data, buf.len);
		copy = (char *) malloc(buf.len + 1);
		if (copy != NULL)
		{
			memcpy(copy, buf.data, buf.len + 1);
			free(cached_json);
			cached_json = copy;
			cached_json_len = (Size) buf.len;
			if (sha != NULL)
				strlcpy(cached_sha256, sha, sizeof(cached_sha256));
			else
				cached_sha256[0] = '\0';
			cache_valid = values_saved;
		}
		else
		{
			*sha256_out = sha;
			*json_len_out = (Size) buf.len;
			return buf.data;
		}
		pfree(buf.data);
		if (sha != NULL)
			pfree(sha);
	}

	*sha256_out = cached_sha256[0] != '\0' ? cached_sha256 : NULL;
	*json_len_out = cached_json_len;
	return cached_json;
}

static double
timestamp_to_unix_seconds(TimestampTz value)
{
	pg_time_t whole_seconds = timestamptz_to_time_t(value);
	TimestampTz whole_timestamp = time_t_to_timestamptz(whole_seconds);
	return (double) whole_seconds +
		(double) (value - whole_timestamp) / 1000000.0;
}

static int64
exact_counter_to_int64(double value)
{
	if (value <= 0.0)
		return 0;
	return (int64) (value + 0.5);
}

/*
 * The per-node hook stays installed for the lifetime of the backend and only
 * annotates the ExplainState that Citracer itself is printing. Replacing the
 * global hook around each serialization is not reentrant: a nested
 * serialization would save Citracer's own hook as its predecessor.
 */
void
citracer_explain_hook_install(void)
{
	previous_explain_per_node_hook = explain_per_node_hook;
	explain_per_node_hook = citracer_explain_per_node_hook;
}

void
citracer_explain_hook_uninstall(void)
{
	explain_per_node_hook = previous_explain_per_node_hook;
	previous_explain_per_node_hook = NULL;
}

static void
citracer_explain_per_node_hook(PlanState *planstate,
							   List *ancestors,
							   const char *relationship,
							   const char *plan_name,
							   ExplainState *es)
{
	Instrumentation total;
	int64 exact_rows;
	int64 exact_loops;
	int64 filtered1;
	int64 filtered2;
	NodeTag plan_tag;

	if (previous_explain_per_node_hook != NULL)
		previous_explain_per_node_hook(planstate, ancestors, relationship,
									   plan_name, es);
	if (es != active_citracer_explain_state || !es->analyze ||
		planstate == NULL || planstate->instrument == NULL)
		return;

	/*
	 * ExecParallelRetrieveInstrumentation already folds each worker into
	 * planstate->instrument. The per-worker copy is for EXPLAIN detail.
	 * Finalize our own copy so the hook cannot change the executor state.
	 */
	total = *planstate->instrument;
	InstrEndLoop(&total);

	exact_rows = exact_counter_to_int64(total.ntuples);
	exact_loops = exact_counter_to_int64(total.nloops);
	filtered1 = exact_counter_to_int64(total.nfiltered1);
	filtered2 = exact_counter_to_int64(total.nfiltered2);

	ExplainPropertyInteger("Citracer Exact Rows", NULL, exact_rows, es);
	ExplainPropertyInteger("Citracer Exact Loops", NULL, exact_loops, es);

	plan_tag = planstate->plan != NULL ? nodeTag(planstate->plan) : T_Invalid;
	if (plan_tag == T_NestLoop || plan_tag == T_MergeJoin ||
		plan_tag == T_HashJoin)
	{
		if (filtered1 > 0)
			ExplainPropertyInteger("Citracer Exact Rows Removed by Join Filter",
								   NULL, filtered1, es);
		if (filtered2 > 0)
			ExplainPropertyInteger("Citracer Exact Rows Removed by Filter",
								   NULL, filtered2, es);
	}
	else if (plan_tag == T_IndexScan || plan_tag == T_IndexOnlyScan ||
			 plan_tag == T_BitmapHeapScan)
	{
		if (filtered1 > 0)
			ExplainPropertyInteger("Citracer Exact Rows Removed by Filter",
								   NULL, filtered1, es);
		if (filtered2 > 0)
			ExplainPropertyInteger("Citracer Exact Rows Removed by Index Recheck",
								   NULL, filtered2, es);
	}
	else
	{
		if (filtered1 > 0)
			ExplainPropertyInteger("Citracer Exact Rows Removed by Filter",
								   NULL, filtered1, es);
		if (filtered2 > 0)
			ExplainPropertyInteger("Citracer Exact Filtered2",
								   NULL, filtered2, es);
	}
}
