#include "postgres.h"

#include <limits.h>

#include "miscadmin.h"
#include "utils/guc.h"

#include "citracer_pg.h"

bool citracer_enabled = false;
bool citracer_capture_citus_internal = false;
bool citracer_capture_citus_control = false;
bool citracer_capture_nested = false;
bool citracer_capture_timing = false;
bool citracer_capture_executor_segments = true;
bool citracer_capture_buffers = true;
bool citracer_capture_wal = false;
bool citracer_verbose = true;
bool citracer_include_query_text = false;
bool citracer_capture_tcp_info = false;
bool citracer_propagate_trace_id = true;
int citracer_min_duration_ms = 0;
int citracer_max_plan_bytes = 16 * 1024 * 1024;
int citracer_queue_slots = 64;
int citracer_queue_event_bytes = 1024 * 1024;
int citracer_batch_events = 64;
int citracer_flush_coalesce_ms = 5;
int citracer_flush_interval_ms = 100;
int citracer_target_enqueue_timeout_ms = 5000;
int citracer_max_window_events = 16384;
int citracer_max_window_bytes = 256 * 1024 * 1024;
int citracer_spool_max_bytes = 512 * 1024 * 1024;
int citracer_spool_max_files = 16384;
int citracer_spool_min_free_bytes = 256 * 1024 * 1024;
bool citracer_spool_fsync = true;
char *citracer_trace_id = NULL;
char *citracer_spool_directory = NULL;
char *citracer_node_id = NULL;
char *citracer_node_role = NULL;
char *citracer_logical_region = NULL;
char *citracer_tcp_info_remote_ports = NULL;

static bool
reject_legacy_global_citus_capture(bool *new_value, void **extra,
								   GucSource source)
{
	(void) extra;
	(void) source;
	if (!*new_value)
		return true;
	GUC_check_errdetail(
		"Use a bounded citracer_capture_window_start(..., include_citus_internal => true) window instead.");
	return false;
}

static bool
validate_runtime_plan_capacity(int *new_value, void **extra, GucSource source)
{
	uint64 queue_capacity;

	(void) extra;
	(void) source;
	if (!IsUnderPostmaster)
		return true;
	queue_capacity = (uint64) citracer_queue_slots *
		(uint64) citracer_queue_event_bytes;
	if ((uint64) *new_value <= queue_capacity)
		return true;
	GUC_check_errdetail(
		"citracer.max_plan_bytes must not exceed queue_slots * queue_event_bytes (%llu bytes).",
		(unsigned long long) queue_capacity);
	return false;
}

void
citracer_define_gucs(void)
{
	DefineCustomBoolVariable("citracer.enabled",
							 "Capture selected PostgreSQL execution plans.",
							 NULL,
							 &citracer_enabled,
							 false,
							 PGC_SUSET,
							 0,
							 NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.capture_citus_internal",
							 "Deprecated unsafe global Citus capture switch; enabling it is rejected.",
							 NULL,
							 &citracer_capture_citus_internal,
							 false,
							 PGC_SUSET,
							 0,
							 reject_legacy_global_citus_capture, NULL, NULL);

	DefineCustomBoolVariable("citracer.capture_citus_control",
							 "Retain Citus control-wrapper plans in addition to task and transfer plans.",
							 NULL,
							 &citracer_capture_citus_control,
							 false,
							 PGC_SUSET,
							 0,
							 NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.capture_nested",
							 "Capture nested statements executed inside a selected statement.",
							 NULL,
							 &citracer_capture_nested,
							 false,
							 PGC_SUSET,
							 0,
							 NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.capture_timing",
							 "Collect per-plan-node timing.",
							 NULL,
							 &citracer_capture_timing,
							 false,
							 PGC_SUSET,
							 0,
							 NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.capture_executor_segments",
							 "Measure independent ExecutorRun and ExecutorFinish intervals.",
							 "Includes waits within calls, not CPU time or pauses between calls.",
							 &citracer_capture_executor_segments,
							 true, PGC_SUSET, 0, NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.capture_buffers",
							 "Collect per-plan-node buffer counters.",
							 NULL,
							 &citracer_capture_buffers,
							 true,
							 PGC_SUSET,
							 0,
							 NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.capture_wal",
							 "Collect per-plan-node WAL counters.",
							 NULL,
							 &citracer_capture_wal,
							 false,
							 PGC_SUSET,
							 0,
							 NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.verbose",
							 "Include verbose plan properties.",
							 NULL,
							 &citracer_verbose,
							 true,
							 PGC_SUSET,
							 0,
							 NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.include_query_text",
							 "Include query text in the structured plan document.",
							 NULL,
							 &citracer_include_query_text,
							 false,
							 PGC_SUSET,
							 0,
							 NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.capture_tcp_info",
							 "Capture query-scoped TCP stream byte deltas for matching outbound sockets.",
							 NULL,
							 &citracer_capture_tcp_info,
							 false,
							 PGC_SUSET,
							 0,
							 NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.propagate_trace_id",
							 "Propagate an exact FDW trace identity through Citus SET LOCAL task sessions.",
							 NULL,
							 &citracer_propagate_trace_id,
							 true,
							 PGC_SUSET,
							 0,
							 NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.min_duration",
							"Minimum completed statement duration to emit, in milliseconds.",
							NULL,
							&citracer_min_duration_ms,
							0,
							0, INT_MAX,
							PGC_SUSET,
							GUC_UNIT_MS,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.max_plan_bytes",
							"Maximum structured event size.",
							NULL,
							&citracer_max_plan_bytes,
							16 * 1024 * 1024,
							1024, 1024 * 1024 * 1024,
							PGC_SUSET,
							GUC_UNIT_BYTE,
							validate_runtime_plan_capacity, NULL, NULL);

	DefineCustomIntVariable("citracer.queue_slots",
							"Number of fixed event slots in shared memory.",
							NULL,
							&citracer_queue_slots,
							64,
							8, 512,
							PGC_POSTMASTER,
							0,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.queue_event_bytes",
							"Maximum payload size of one shared-memory queue slot.",
							NULL,
							&citracer_queue_event_bytes,
							1024 * 1024,
							64 * 1024, 4 * 1024 * 1024,
							PGC_POSTMASTER,
							GUC_UNIT_BYTE,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.batch_events",
							"Maximum number of plan events in one spool batch.",
							NULL,
							&citracer_batch_events,
							64,
							1, 4096,
							PGC_SIGHUP,
							0,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.flush_interval",
							"Maximum delay before the background writer checks the queue.",
							NULL,
							&citracer_flush_interval_ms,
							100,
							10, 60000,
							PGC_SIGHUP,
							GUC_UNIT_MS,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.flush_coalesce",
							"Delay after a latch wakeup to combine a short event burst.",
							NULL,
							&citracer_flush_coalesce_ms,
							5,
							0, 100,
							PGC_SIGHUP,
							GUC_UNIT_MS,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.target_enqueue_timeout",
							"Maximum time an exact target event waits for shared queue capacity.",
							"Zero drops the event immediately when the queue is full.",
							&citracer_target_enqueue_timeout_ms,
							5000,
							0, 60000,
							PGC_SIGHUP,
							GUC_UNIT_MS,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.max_window_events",
							"Hard event budget for one broad capture window.",
							NULL,
							&citracer_max_window_events,
							16384,
							1, 1000000,
							PGC_SIGHUP,
							0,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.max_window_bytes",
							"Hard serialized-byte budget for one broad capture window.",
							NULL,
							&citracer_max_window_bytes,
							256 * 1024 * 1024,
							1024 * 1024, INT_MAX,
							PGC_SIGHUP,
							GUC_UNIT_BYTE,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.spool_max_bytes",
							"Maximum bytes retained in published or temporary Citracer spool batches.",
							NULL,
							&citracer_spool_max_bytes,
							512 * 1024 * 1024,
							64 * 1024 * 1024, INT_MAX,
							PGC_SIGHUP,
							GUC_UNIT_BYTE,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.spool_max_files",
							"Maximum number of published or temporary Citracer spool batches.",
							NULL,
							&citracer_spool_max_files,
							16384,
							16, 1000000,
							PGC_SIGHUP,
							0,
							NULL, NULL, NULL);

	DefineCustomIntVariable("citracer.spool_min_free_bytes",
							"Filesystem free-space reserve protected from Citracer spool writes.",
							NULL,
							&citracer_spool_min_free_bytes,
							256 * 1024 * 1024,
							0, INT_MAX,
							PGC_SIGHUP,
							GUC_UNIT_BYTE,
							NULL, NULL, NULL);

	DefineCustomBoolVariable("citracer.spool_fsync",
							 "Flush each completed batch before atomic publication.",
							 NULL,
							 &citracer_spool_fsync,
							 true,
							 PGC_SIGHUP,
							 0,
							 NULL, NULL, NULL);

	DefineCustomStringVariable("citracer.trace_id",
							   "Trace identifier attached to explicitly selected statements.",
							   NULL,
							   &citracer_trace_id,
							   "",
							   PGC_USERSET,
							   0,
							   NULL, NULL, NULL);

	DefineCustomStringVariable("citracer.spool_directory",
							   "Directory receiving atomic Citracer event files.",
							   NULL,
							   &citracer_spool_directory,
							   "",
							   PGC_SIGHUP,
							   0,
							   NULL, NULL, NULL);

	DefineCustomStringVariable("citracer.node_id", "Stable node identifier.", NULL,
							   &citracer_node_id, "", PGC_SIGHUP, 0, NULL, NULL, NULL);
	DefineCustomStringVariable("citracer.node_role", "Node role in the distributed trace.", NULL,
							   &citracer_node_role, "", PGC_SIGHUP, 0, NULL, NULL, NULL);
	DefineCustomStringVariable("citracer.logical_region", "Logical region identifier.", NULL,
							   &citracer_logical_region, "", PGC_SIGHUP, 0, NULL, NULL, NULL);
	DefineCustomStringVariable("citracer.tcp_info_remote_ports",
							   "Comma-separated remote TCP ports eligible for query-scoped byte capture.",
							   NULL, &citracer_tcp_info_remote_ports, "5432", PGC_SIGHUP, 0,
							   NULL, NULL, NULL);

	MarkGUCPrefixReserved("citracer");
}
