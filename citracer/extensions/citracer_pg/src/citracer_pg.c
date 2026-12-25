#include "postgres.h"

#include "fmgr.h"
#include "miscadmin.h"
#include "utils/json.h"
#include "utils/builtins.h"
#include "utils/guc.h"

#include "citracer_pg.h"

PG_MODULE_MAGIC;

void _PG_init(void);
void _PG_fini(void);
PG_FUNCTION_INFO_V1(citracer_pg_version);
PG_FUNCTION_INFO_V1(citracer_capture_window_start_sql);
PG_FUNCTION_INFO_V1(citracer_capture_window_stop_sql);
PG_FUNCTION_INFO_V1(citracer_capture_window_status_sql);
PG_FUNCTION_INFO_V1(citracer_capture_capabilities_sql);

static void require_superuser(void);
static void validate_capture_id(const char *capture_id);
static text *capture_window_json(const CitracerCaptureWindow *window,
								 bool changed);
static double timestamp_to_unix_seconds(TimestampTz value);

void
_PG_init(void)
{
	citracer_define_gucs();
	if (!process_shared_preload_libraries_in_progress)
		ereport(ERROR,
				(errmsg("citracer_pg must be loaded through shared_preload_libraries")));
	citracer_install_shmem_hook();
	citracer_register_background_worker();
	citracer_install_hooks();
}

void
_PG_fini(void)
{
	citracer_uninstall_hooks();
	citracer_uninstall_shmem_hook();
}

Datum
citracer_pg_version(PG_FUNCTION_ARGS)
{
	PG_RETURN_TEXT_P(cstring_to_text("0.10.0"));
}

Datum
citracer_capture_capabilities_sql(PG_FUNCTION_ARGS)
{
	StringInfoData output;
	bool citus_available =
		GetConfigOptionByName("citus.propagate_set_commands", NULL, true) != NULL;
	bool coordinator_propagation = citus_available &&
		citracer_node_role != NULL && strcmp(citracer_node_role, "coordinator") == 0;

	initStringInfo(&output);
	appendStringInfo(&output,
					 "{\"schema_version\":1,\"extension_version\":\"0.10.0\","
					 "\"exact_session_capture\":true,"
					 "\"exact_citus_trace_acceptance\":%s,"
					 "\"exact_citus_set_local_propagation\":%s,"
					 "\"candidate_window_fallback\":true,"
					 "\"capture_scoped_queue_peak\":true,"
					 "\"multi_slot_plan_events\":true,"
					 "\"executor_lifecycle_events\":true,"
					 "\"executor_segments\":true,"
					 "\"executor_segments_opt_in\":false,"
					 "\"citus_broadcast_read_file_bytes\":true,"
					 "\"reentrant_plan_serialization\":true,"
					 "\"target_enqueue\":\"bounded_wait\"}",
					 citus_available ? "true" : "false",
					 coordinator_propagation ? "true" : "false");
	PG_RETURN_TEXT_P(cstring_to_text(output.data));
}

Datum
citracer_capture_window_start_sql(PG_FUNCTION_ARGS)
{
	char *capture_id = text_to_cstring(PG_GETARG_TEXT_PP(0));
	int ttl_seconds = PG_GETARG_INT32(1);
	bool include_untraced = PG_GETARG_BOOL(2);
	bool include_citus_internal = PG_GETARG_BOOL(3);
	CitracerCaptureWindow window;

	require_superuser();
	validate_capture_id(capture_id);
	if (ttl_seconds < 1 || ttl_seconds > 86400)
		ereport(ERROR, (errmsg("capture TTL must be between 1 and 86400 seconds")));
	citracer_capture_window_start(capture_id, ttl_seconds, include_untraced,
								 include_citus_internal, &window);
	PG_RETURN_TEXT_P(capture_window_json(&window, true));
}

Datum
citracer_capture_window_stop_sql(PG_FUNCTION_ARGS)
{
	char *capture_id = text_to_cstring(PG_GETARG_TEXT_PP(0));
	CitracerCaptureWindow window;
	bool stopped;

	require_superuser();
	validate_capture_id(capture_id);
	stopped = citracer_capture_window_stop(capture_id, &window);
	PG_RETURN_TEXT_P(capture_window_json(&window, stopped));
}

Datum
citracer_capture_window_status_sql(PG_FUNCTION_ARGS)
{
	CitracerCaptureWindow window;

	require_superuser();
	(void) citracer_capture_window_snapshot(&window);
	PG_RETURN_TEXT_P(capture_window_json(&window, false));
}

static void
require_superuser(void)
{
	if (!superuser())
		ereport(ERROR, (errmsg("citracer capture-window control requires superuser")));
}

static void
validate_capture_id(const char *capture_id)
{
	Size length = strlen(capture_id);
	Size index;

	if (length == 0 || length > CITRACER_CAPTURE_ID_MAX)
		ereport(ERROR, (errmsg("invalid citracer capture ID length")));
	for (index = 0; index < length; index++)
	{
		unsigned char character = (unsigned char) capture_id[index];

		if (!((character >= 'A' && character <= 'Z') ||
			  (character >= 'a' && character <= 'z') ||
			  (character >= '0' && character <= '9') ||
			  character == '.' || character == '_' || character == ':' ||
			  character == '-'))
			ereport(ERROR, (errmsg("invalid character in citracer capture ID")));
	}
}

static text *
capture_window_json(const CitracerCaptureWindow *window, bool changed)
{
	StringInfoData output;

	initStringInfo(&output);
	appendStringInfo(&output,
					 "{\"active\":%s,\"changed\":%s,\"generation\":" UINT64_FORMAT
					 ",\"include_untraced\":%s,\"include_citus_internal\":%s,"
					 "\"budget_exhausted\":%s,\"peak_queue_depth\":%u,"
					 "\"admitted_events\":" UINT64_FORMAT
					 ",\"admitted_bytes\":" UINT64_FORMAT ",\"max_events\":" UINT64_FORMAT
					 ",\"max_bytes\":" UINT64_FORMAT ",\"stop_reason\":",
					 window->active ? "true" : "false",
					 changed ? "true" : "false", window->generation,
					 window->include_untraced ? "true" : "false",
					 window->include_citus_internal ? "true" : "false",
					 window->budget_exhausted ? "true" : "false",
					 window->peak_queue_depth,
					 window->admitted_events, window->admitted_bytes,
					 window->max_events, window->max_bytes);
	if (window->stop_reason[0] == '\0')
		appendStringInfoString(&output, "null");
	else
		escape_json(&output, window->stop_reason);
	appendStringInfoString(&output, ",\"capture_id\":");
	if (window->capture_id[0] == '\0')
		appendStringInfoString(&output, "null");
	else
		escape_json(&output, window->capture_id);
	appendStringInfoString(&output, ",\"started_at_unix\":");
	if (window->started_at == 0)
		appendStringInfoString(&output, "null");
	else
		appendStringInfo(&output, "%.6f", timestamp_to_unix_seconds(window->started_at));
	appendStringInfoString(&output, ",\"expires_at_unix\":");
	if (window->expires_at == 0)
		appendStringInfoString(&output, "null}");
	else
		appendStringInfo(&output, "%.6f}", timestamp_to_unix_seconds(window->expires_at));
	return cstring_to_text(output.data);
}

static double
timestamp_to_unix_seconds(TimestampTz value)
{
	pg_time_t whole_seconds = timestamptz_to_time_t(value);
	TimestampTz whole_timestamp = time_t_to_timestamptz(whole_seconds);
	return (double) whole_seconds +
		(double) (value - whole_timestamp) / 1000000.0;
}
