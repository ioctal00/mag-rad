#ifndef CITRACER_PG_H
#define CITRACER_PG_H

#include "postgres.h"

#include "executor/executor.h"
#include "lib/stringinfo.h"
#include "utils/timestamp.h"

#define CITRACER_CAPTURE_ID_MAX 128
#define CITRACER_MAX_PARTITION_RESULTS 8192
#define CITRACER_MAX_TCP_SOCKETS 128
#define CITRACER_TCP_ADDRESS_MAX 64
#define CITRACER_MAX_FDW_BRANCHES 256
#define CITRACER_FDW_BRANCH_ID_MAX 48
#define CITRACER_MAX_BROADCAST_READ_RESULTS 64

#define CITRACER_FLAG_SPOOL_GUARD      (1U << 0)
#define CITRACER_FLAG_WINDOW_UNTRACED  (1U << 1)
#define CITRACER_FLAG_WINDOW_CITUS     (1U << 2)
#define CITRACER_FLAG_WINDOW_ACTIVE    (1U << 3)
#define CITRACER_FLAG_FLUSH_URGENT     (1U << 4)

extern bool citracer_enabled;
extern bool citracer_capture_citus_internal;
extern bool citracer_capture_citus_control;
extern bool citracer_capture_nested;
extern bool citracer_capture_timing;
extern bool citracer_capture_executor_segments;
extern bool citracer_capture_buffers;
extern bool citracer_capture_wal;
extern bool citracer_verbose;
extern bool citracer_include_query_text;
extern bool citracer_capture_tcp_info;
extern bool citracer_propagate_trace_id;
extern int citracer_min_duration_ms;
extern int citracer_max_plan_bytes;
extern int citracer_queue_slots;
extern int citracer_queue_event_bytes;
extern int citracer_batch_events;
extern int citracer_flush_coalesce_ms;
extern int citracer_flush_interval_ms;
extern int citracer_target_enqueue_timeout_ms;
extern int citracer_max_window_events;
extern int citracer_max_window_bytes;
extern int citracer_spool_max_bytes;
extern int citracer_spool_max_files;
extern int citracer_spool_min_free_bytes;
extern bool citracer_spool_fsync;
extern char *citracer_trace_id;
extern char *citracer_spool_directory;
extern char *citracer_node_id;
extern char *citracer_node_role;
extern char *citracer_logical_region;
extern char *citracer_tcp_info_remote_ports;

typedef struct CitracerQueueStats
{
	TimestampTz queue_started_at;
	uint32 queue_slots;
	uint32 event_bytes;
	uint32 depth;
	uint32 queued_events;
	uint32 high_watermark;
	uint32 capture_peak_depth;
	uint64 enqueued;
	uint64 dequeued;
	uint64 persisted;
	uint64 batches_written;
	uint64 dropped_full;
	uint64 dropped_oversize;
	uint64 dropped_unavailable;
	uint64 write_failures;
	uint64 events_lost_on_write;
	uint64 target_enqueue_waits;
	uint64 target_enqueue_wait_ms;
	uint64 target_enqueue_timeouts;
	uint64 dropped_window_budget;
	uint64 dropped_window_closed;
	uint64 dropped_spool_guard;
	uint64 spool_guard_trips;
	bool spool_guard_active;
	TimestampTz last_flush_at;
} CitracerQueueStats;

typedef struct CitracerCaptureWindow
{
	bool active;
	bool include_untraced;
	bool include_citus_internal;
	bool budget_exhausted;
	uint64 generation;
	uint32 peak_queue_depth;
	uint64 admitted_events;
	uint64 admitted_bytes;
	uint64 max_events;
	uint64 max_bytes;
	TimestampTz started_at;
	TimestampTz expires_at;
	char stop_reason[32];
	char capture_id[CITRACER_CAPTURE_ID_MAX + 1];
} CitracerCaptureWindow;

typedef enum CitracerCaptureMode
{
	CITRACER_CAPTURE_NONE = 0,
	CITRACER_CAPTURE_EXACT_SESSION,
	CITRACER_CAPTURE_EXACT_FDW_MARKER,
	CITRACER_CAPTURE_EXACT_PROPAGATED,
	CITRACER_CAPTURE_CANDIDATE_WINDOW
} CitracerCaptureMode;

typedef enum CitracerTracePropagationStatus
{
	CITRACER_PROPAGATION_NOT_APPLICABLE = 0,
	CITRACER_PROPAGATION_APPLIED,
	CITRACER_PROPAGATION_DISABLED,
	CITRACER_PROPAGATION_UNSUPPORTED,
	CITRACER_PROPAGATION_NOT_IN_TRANSACTION
} CitracerTracePropagationStatus;

typedef struct CitracerEventContext
{
	bool window_active;
	CitracerCaptureMode capture_mode;
	CitracerTracePropagationStatus propagation_status;
	uint64 capture_window_generation;
	char trace_id[CITRACER_CAPTURE_ID_MAX + 1];
	char capture_window_id[CITRACER_CAPTURE_ID_MAX + 1];
} CitracerEventContext;

typedef struct CitracerCitusIdentity
{
	bool available;
	uint64 global_pid;
	const char *source;
} CitracerCitusIdentity;

typedef enum CitracerResultKind
{
	CITRACER_RESULT_NONE = 0,
	CITRACER_RESULT_PARTITION_PRODUCER,
	CITRACER_RESULT_INTERMEDIATE_FETCH,
	CITRACER_RESULT_BROADCAST_READ
} CitracerResultKind;

typedef struct CitracerPartitionResult
{
	int32 partition_index;
	char *result_id;
	bool rows_observed;
	uint64 rows_written;
	bool bytes_observed;
	uint64 bytes_written;
} CitracerPartitionResult;

/*
 * One result ID named by read_intermediate_result('<id>', ...) in a captured
 * statement, with the exact size of the transaction-local file that Citus
 * reads for it. Citus subplan broadcasts (COPY ... WITH (format result)) are
 * the producer of these files on remote workers.
 */
typedef struct CitracerBroadcastReadResult
{
	char *result_id;
	bool bytes_observed;
	uint64 file_bytes;
} CitracerBroadcastReadResult;

typedef struct CitracerResultCapture
{
	CitracerResultKind kind;
	MemoryContext memory_context;
	uint64 output_row_count;
	bool fetch_bytes_observed;
	uint64 fetch_bytes;
	const char *fetch_bytes_source;
	uint32 fetch_result_id_count;
	uint32 fetch_missing_result_file_count;
	CitracerPartitionResult *partition_results;
	uint32 partition_result_count;
	uint32 partition_result_capacity;
	uint64 dropped_partition_results;
	bool broadcast_read_measured;
	bool broadcast_transaction_observed;
	bool broadcast_result_id_unparsed;
	uint32 broadcast_initiator_node_identifier;
	uint64 broadcast_transaction_number;
	CitracerBroadcastReadResult *broadcast_results;
	uint32 broadcast_result_count;
	uint32 broadcast_dropped_result_count;
} CitracerResultCapture;

#define CITRACER_MAX_EXECUTOR_SEGMENTS 65536

typedef struct CitracerExecutorBoundary
{
	TimestampTz wall;
	uint64 monotonic_ns;
	double uncertainty_ms;
	bool valid;
} CitracerExecutorBoundary;

typedef struct CitracerExecutorSegment
{
	uint64 call_index;
	bool is_finish;
	bool ended;
	bool aborted;
	CitracerExecutorBoundary start;
	CitracerExecutorBoundary end;
} CitracerExecutorSegment;

typedef struct CitracerExecutorTiming
{
	bool enabled;
	bool failed;
	MemoryContext memory_context;
	uint64 call_count;
	uint64 dropped_segment_count;
	uint32 count;
	uint32 capacity;
	CitracerExecutorSegment *segments;
} CitracerExecutorTiming;

int citracer_executor_segment_start(CitracerExecutorTiming *timing, bool is_finish);
void citracer_executor_segment_end(CitracerExecutorTiming *timing, int index,
								   bool aborted);
void citracer_executor_timing_json(StringInfo output,
								 const CitracerExecutorTiming *timing,
								 bool terminal_complete);

typedef struct CitracerTcpSocketSample
{
	bool valid;
	bool cookie_observed;
	uint64 socket_cookie;
	int address_family;
	char local_address[CITRACER_TCP_ADDRESS_MAX];
	char remote_address[CITRACER_TCP_ADDRESS_MAX];
	uint16 local_port;
	uint16 remote_port;
	uint64 bytes_received;
	uint64 bytes_acked;
} CitracerTcpSocketSample;

typedef struct CitracerTcpSocketDelta
{
	CitracerTcpSocketSample socket;
	bool opened_during_query;
	uint64 bytes_received;
	uint64 bytes_acked;
} CitracerTcpSocketDelta;

typedef struct CitracerFdwBranchObservation
{
	char branch_id[CITRACER_FDW_BRANCH_ID_MAX];
	Oid server_oid;
	uint32 cursor_number;
	bool async_capable;
	bool coverage_complete;
	int fetch_size;
	uint32 fetch_batch_count;
	uint64 fetched_rows;
	uint32 rescan_count;
	uint32 local_rescan_count;
	uint32 async_handoff_count;
	uint32 sample_error_count;
	uint64 bytes_received;
	CitracerTcpSocketSample socket;
} CitracerFdwBranchObservation;

typedef struct CitracerTcpCapture
{
	bool enabled;
	bool supported;
	bool baseline_complete;
	bool final_complete;
	uint32 baseline_count;
	uint32 final_count;
	uint32 delta_count;
	uint32 dropped_baseline_sockets;
	uint32 dropped_final_sockets;
	uint32 closed_before_final_sample;
	uint32 sample_error_count;
	uint32 branch_count;
	uint32 dropped_branches;
	CitracerTcpSocketSample baseline[CITRACER_MAX_TCP_SOCKETS];
	CitracerTcpSocketSample final[CITRACER_MAX_TCP_SOCKETS];
	CitracerTcpSocketDelta deltas[CITRACER_MAX_TCP_SOCKETS];
	CitracerFdwBranchObservation branches[CITRACER_MAX_FDW_BRANCHES];
} CitracerTcpCapture;

void citracer_define_gucs(void);
void citracer_citus_identity(CitracerCitusIdentity *identity);
void citracer_install_hooks(void);
void citracer_uninstall_hooks(void);
void citracer_citus_fetch_install(void);
void citracer_explain_hook_install(void);
void citracer_explain_hook_uninstall(void);
void citracer_citus_fetch_uninstall(void);
void citracer_citus_fetch_observe_query(QueryDesc *query_desc);
void citracer_citus_fetch_complete(QueryDesc *query_desc,
									CitracerResultCapture *capture);
bool citracer_citus_is_broadcast_read_query(const char *query_text);
void citracer_citus_broadcast_read_complete(QueryDesc *query_desc,
											CitracerResultCapture *capture);
void citracer_capture_event(QueryDesc *query_desc, int nesting_level,
								uint64 backend_statement_sequence,
								bool parent_sequence_valid,
								uint64 parent_backend_statement_sequence,
								const CitracerEventContext *event_context,
								const CitracerResultCapture *result_capture,
								 const CitracerTcpCapture *tcp_capture,
								 const CitracerExecutorTiming *executor_timing,
								 const char *parent_link_status,
								 const char *cached_source_sha256);
void citracer_capture_lifecycle_event(QueryDesc *query_desc, int nesting_level,
									 uint64 backend_statement_sequence,
									 bool parent_sequence_valid,
									 uint64 parent_backend_statement_sequence,
									 const CitracerEventContext *event_context,
									 TimestampTz started_at,
									 const char *status,
									 const char *reason,
									 const CitracerExecutorTiming *executor_timing,
									 const char *parent_link_status,
									 const char *cached_source_sha256);
char *citracer_text_sha256(const char *source_text, Size source_length);
void citracer_tcp_capture_start(CitracerTcpCapture *capture);
void citracer_tcp_capture_finish(CitracerTcpCapture *capture);
bool citracer_tcp_sample_socket(int socket_fd,
								CitracerTcpSocketSample *sample,
								uint32 *error_count);
bool citracer_tcp_sample_counters_only(int socket_fd,
									   CitracerTcpSocketSample *sample,
									   uint32 *error_count);
bool citracer_tcp_received_delta(const CitracerTcpSocketSample *before,
								 const CitracerTcpSocketSample *after,
								 uint64 *bytes_received);
void citracer_fdw_network_install(QueryDesc *query_desc,
								  CitracerTcpCapture *capture);
void citracer_fdw_network_finish(CitracerTcpCapture *capture);
void citracer_fdw_network_cleanup(CitracerTcpCapture *capture);
void citracer_install_shmem_hook(void);
void citracer_uninstall_shmem_hook(void);
uint32 citracer_queue_fast_flags(void);
uint64 citracer_queue_get_tsc_mult_q32(void);
void citracer_queue_set_tsc_mult_q32(uint64 mult_q32);
bool citracer_enqueue_event(const char *payload, Size payload_size);
bool citracer_enqueue_target_event(const char *payload, Size payload_size,
								  int timeout_ms);
void citracer_queue_register_writer(int proc_number, int pid);
void citracer_queue_unregister_writer(int proc_number, int pid);
void citracer_queue_record_oversize_drop(void);
bool citracer_dequeue_event(char *payload, Size payload_capacity,
							Size *payload_size);
void citracer_queue_stats(CitracerQueueStats *stats);
void citracer_queue_record_persisted(uint64 event_count, TimestampTz flushed_at);
void citracer_queue_record_write_failure(uint64 event_count);
void citracer_queue_trip_spool_guard(void);
void citracer_queue_clear_spool_guard(void);
bool citracer_capture_window_snapshot(CitracerCaptureWindow *window);
bool citracer_capture_window_admit_event(uint64 generation, Size payload_size);
void citracer_capture_window_start(const char *capture_id, int ttl_seconds,
								   bool include_untraced,
								   bool include_citus_internal,
								   CitracerCaptureWindow *window);
bool citracer_capture_window_stop(const char *capture_id,
								 CitracerCaptureWindow *window);
void citracer_register_background_worker(void);
void citracer_background_worker_main(Datum main_arg);
void citracer_fast_instr_calibrate(void);
void citracer_fast_instr_install(QueryDesc *query_desc);
void citracer_fast_instr_finish(QueryDesc *query_desc);
int citracer_fast_instr_stack_depth(void);
void citracer_fast_instr_restore_stack(int saved_depth);

#endif
