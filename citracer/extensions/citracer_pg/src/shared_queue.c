#include "postgres.h"

#include "miscadmin.h"
#include "port/atomics.h"
#include "portability/instr_time.h"
#include "storage/ipc.h"
#include "storage/lwlock.h"
#include "storage/latch.h"
#include "storage/proc.h"
#include "storage/procarray.h"
#include "storage/procnumber.h"
#include "storage/shmem.h"
#include "utils/memutils.h"

#include "citracer_pg.h"

#define CITRACER_QUEUE_MAGIC 0x43545252U
#define CITRACER_LWLOCK_TRANCHE "citracer_pg_queue"
#define CITRACER_CHUNK_CONTINUES (1U << 31)
#define CITRACER_CHUNK_LENGTH_MASK (~CITRACER_CHUNK_CONTINUES)

typedef struct CitracerSharedQueue
{
	TimestampTz queue_started_at;
	uint32 magic;
	uint32 queue_slots;
	uint32 event_bytes;
	uint32 head;
	uint32 tail;
	uint32 depth;
	uint32 queued_events;
	uint32 high_watermark;
	int32 writer_proc_number;
	int32 writer_pid;
	int32 waiter_proc_number;
	int32 waiter_pid;
	pg_atomic_uint32 fast_flags;
	pg_atomic_uint64 tsc_mult_q32;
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
	bool capture_window_active;
	bool capture_window_include_untraced;
	bool capture_window_include_citus_internal;
	bool capture_window_budget_exhausted;
	uint64 capture_window_generation;
	uint32 capture_window_peak_queue_depth;
	uint64 capture_window_admitted_events;
	uint64 capture_window_admitted_bytes;
	uint64 capture_window_max_events;
	uint64 capture_window_max_bytes;
	TimestampTz capture_window_started_at;
	TimestampTz capture_window_expires_at;
	char capture_window_stop_reason[32];
	char capture_window_id[CITRACER_CAPTURE_ID_MAX + 1];
} CitracerSharedQueue;

static shmem_startup_hook_type previous_shmem_startup_hook = NULL;
static shmem_request_hook_type previous_shmem_request_hook = NULL;
static CitracerSharedQueue *shared_queue = NULL;
static LWLock *queue_lock = NULL;

static Size queue_header_size(void);
static Size queue_lengths_size(void);
static Size queue_shared_size(void);
static uint32 *queue_lengths(void);
static char *queue_payload(uint32 slot);
static void citracer_shmem_request(void);
static void citracer_shmem_startup(void);
static void capture_window_copy(CitracerCaptureWindow *window);
static void capture_window_clear(void);
static void update_fast_flags_locked(void);
static void wake_writer(int writer_proc_number, int writer_pid);
static uint32 required_slots(Size payload_size);
static void enqueue_chunks_locked(const char *payload, Size payload_size,
								  uint32 slots_required);

static void
citracer_shmem_request(void)
{
	uint64 queue_capacity;

	if (previous_shmem_request_hook != NULL)
		previous_shmem_request_hook();
	queue_capacity = (uint64) citracer_queue_slots *
		(uint64) citracer_queue_event_bytes;
	if ((uint64) citracer_max_plan_bytes > queue_capacity)
		ereport(ERROR,
				(errmsg("invalid citracer_pg shared queue configuration"),
				 errdetail("citracer.max_plan_bytes is %d bytes, but the queue can hold at most %llu bytes for one logical event.",
						   citracer_max_plan_bytes,
						   (unsigned long long) queue_capacity),
				 errhint("Increase citracer.queue_slots or citracer.queue_event_bytes, or lower citracer.max_plan_bytes.")));
	RequestAddinShmemSpace(queue_shared_size());
	RequestNamedLWLockTranche(CITRACER_LWLOCK_TRANCHE, 1);
}

void
citracer_install_shmem_hook(void)
{
	previous_shmem_request_hook = shmem_request_hook;
	shmem_request_hook = citracer_shmem_request;
	previous_shmem_startup_hook = shmem_startup_hook;
	shmem_startup_hook = citracer_shmem_startup;
}

void
citracer_uninstall_shmem_hook(void)
{
	shmem_request_hook = previous_shmem_request_hook;
	shmem_startup_hook = previous_shmem_startup_hook;
}

static void
citracer_shmem_startup(void)
{
	bool found;

	if (previous_shmem_startup_hook != NULL)
		previous_shmem_startup_hook();

	LWLockAcquire(AddinShmemInitLock, LW_EXCLUSIVE);
	shared_queue = ShmemInitStruct("citracer_pg shared queue",
								   queue_shared_size(), &found);
	if (!found)
	{
		MemSet(shared_queue, 0, queue_shared_size());
		shared_queue->queue_started_at = GetCurrentTimestamp();
		shared_queue->magic = CITRACER_QUEUE_MAGIC;
		shared_queue->queue_slots = (uint32) citracer_queue_slots;
		shared_queue->event_bytes = (uint32) citracer_queue_event_bytes;
		shared_queue->writer_proc_number = INVALID_PROC_NUMBER;
		shared_queue->waiter_proc_number = INVALID_PROC_NUMBER;
		pg_atomic_init_u32(&shared_queue->fast_flags, 0);
		pg_atomic_init_u64(&shared_queue->tsc_mult_q32, 0);
	}
	LWLockRelease(AddinShmemInitLock);

	queue_lock = &GetNamedLWLockTranche(CITRACER_LWLOCK_TRANCHE)[0].lock;
	if (shared_queue->magic != CITRACER_QUEUE_MAGIC ||
		shared_queue->queue_slots != (uint32) citracer_queue_slots ||
		shared_queue->event_bytes != (uint32) citracer_queue_event_bytes)
		ereport(FATAL,
				(errmsg("citracer_pg shared queue configuration mismatch")));
}

uint32
citracer_queue_fast_flags(void)
{
	if (shared_queue == NULL)
		return 0;
	return pg_atomic_read_u32(&shared_queue->fast_flags);
}

uint64
citracer_queue_get_tsc_mult_q32(void)
{
	if (shared_queue == NULL)
		return 0;
	return pg_atomic_read_u64(&shared_queue->tsc_mult_q32);
}

void
citracer_queue_set_tsc_mult_q32(uint64 mult_q32)
{
	if (shared_queue == NULL)
		return;
	pg_atomic_write_u64(&shared_queue->tsc_mult_q32, mult_q32);
}

static void
update_fast_flags_locked(void)
{
	uint32 flags = 0;

	if (shared_queue->spool_guard_active)
		flags |= CITRACER_FLAG_SPOOL_GUARD;
	if (shared_queue->capture_window_active)
	{
		flags |= CITRACER_FLAG_WINDOW_ACTIVE;
		if (!shared_queue->capture_window_budget_exhausted)
		{
			if (shared_queue->capture_window_include_untraced)
				flags |= CITRACER_FLAG_WINDOW_UNTRACED;
			if (shared_queue->capture_window_include_citus_internal)
				flags |= CITRACER_FLAG_WINDOW_CITUS;
		}
	}
	pg_atomic_write_u32(&shared_queue->fast_flags, flags);
}

bool
citracer_enqueue_event(const char *payload, Size payload_size)
{
	uint32 slots_required;
	int writer_proc_number = INVALID_PROC_NUMBER;
	int writer_pid = 0;
	bool should_wake_writer = false;

	if (shared_queue == NULL || queue_lock == NULL)
		return false;

	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	if (shared_queue->spool_guard_active)
	{
		shared_queue->dropped_spool_guard++;
		LWLockRelease(queue_lock);
		return false;
	}
	slots_required = required_slots(payload_size);
	if (slots_required == 0 || slots_required > shared_queue->queue_slots)
	{
		shared_queue->dropped_oversize++;
		LWLockRelease(queue_lock);
		return false;
	}
	if (slots_required > shared_queue->queue_slots - shared_queue->depth)
	{
		shared_queue->dropped_full++;
		LWLockRelease(queue_lock);
		return false;
	}

	should_wake_writer = shared_queue->depth == 0 ||
		(shared_queue->depth + slots_required >= shared_queue->queue_slots / 2);
	enqueue_chunks_locked(payload, payload_size, slots_required);
	if (should_wake_writer)
	{
		writer_proc_number = shared_queue->writer_proc_number;
		writer_pid = shared_queue->writer_pid;
	}
	LWLockRelease(queue_lock);

	if (should_wake_writer)
		wake_writer(writer_proc_number, writer_pid);
	return true;
}

bool
citracer_enqueue_target_event(const char *payload, Size payload_size,
							  int timeout_ms)
{
	instr_time started_at;
	bool waited = false;

	if (shared_queue == NULL || queue_lock == NULL)
		return false;

	INSTR_TIME_SET_CURRENT(started_at);
	for (;;)
	{
		uint32 slots_required;
		int writer_proc_number;
		int writer_pid;
		instr_time elapsed;
		uint64 elapsed_ms;
		int wait_result;

		LWLockAcquire(queue_lock, LW_EXCLUSIVE);
		if (waited && shared_queue->waiter_proc_number == MyProcNumber &&
			shared_queue->waiter_pid == MyProcPid)
		{
			shared_queue->waiter_proc_number = INVALID_PROC_NUMBER;
			shared_queue->waiter_pid = 0;
		}
		if (shared_queue->spool_guard_active)
		{
			shared_queue->dropped_spool_guard++;
			LWLockRelease(queue_lock);
			return false;
		}
		slots_required = required_slots(payload_size);
		if (slots_required == 0 || slots_required > shared_queue->queue_slots)
		{
			shared_queue->dropped_oversize++;
			LWLockRelease(queue_lock);
			return false;
		}
		if (slots_required <= shared_queue->queue_slots - shared_queue->depth)
		{
			bool should_wake_writer = shared_queue->depth == 0 ||
				(shared_queue->depth + slots_required >= shared_queue->queue_slots / 2);

			enqueue_chunks_locked(payload, payload_size, slots_required);
			writer_proc_number = shared_queue->writer_proc_number;
			writer_pid = shared_queue->writer_pid;
			if (waited)
			{
				INSTR_TIME_SET_CURRENT(elapsed);
				INSTR_TIME_SUBTRACT(elapsed, started_at);
				shared_queue->target_enqueue_wait_ms +=
					(uint64) INSTR_TIME_GET_MILLISEC(elapsed);
			}
			LWLockRelease(queue_lock);
			if (should_wake_writer)
				wake_writer(writer_proc_number, writer_pid);
			return true;
		}

		if (!waited)
		{
			shared_queue->target_enqueue_waits++;
			waited = true;
		}
		INSTR_TIME_SET_CURRENT(elapsed);
		INSTR_TIME_SUBTRACT(elapsed, started_at);
		elapsed_ms = (uint64) INSTR_TIME_GET_MILLISEC(elapsed);
		if (elapsed_ms >= (uint64) timeout_ms)
		{
			shared_queue->target_enqueue_wait_ms += elapsed_ms;
			shared_queue->target_enqueue_timeouts++;
			LWLockRelease(queue_lock);
			return false;
		}
		shared_queue->waiter_proc_number = MyProcNumber;
		shared_queue->waiter_pid = MyProcPid;
		writer_proc_number = shared_queue->writer_proc_number;
		writer_pid = shared_queue->writer_pid;
		LWLockRelease(queue_lock);

		wake_writer(writer_proc_number, writer_pid);
		wait_result = WaitLatch(MyLatch,
							WL_LATCH_SET | WL_TIMEOUT | WL_POSTMASTER_DEATH,
							Min(5L, (long) timeout_ms - (long) elapsed_ms), 0);
		ResetLatch(MyLatch);
		if (wait_result & WL_POSTMASTER_DEATH)
			proc_exit(1);
		CHECK_FOR_INTERRUPTS();
	}
}

static uint32
required_slots(Size payload_size)
{
	if (payload_size == 0 || shared_queue == NULL || shared_queue->event_bytes == 0)
		return 0;
	return (uint32) ((payload_size + shared_queue->event_bytes - 1) /
						 shared_queue->event_bytes);
}

static void
enqueue_chunks_locked(const char *payload, Size payload_size,
					  uint32 slots_required)
{
	uint32 *lengths = queue_lengths();
	Size offset = 0;
	uint32 index;

	for (index = 0; index < slots_required; index++)
	{
		uint32 slot = shared_queue->tail;
		Size chunk_size = Min((Size) shared_queue->event_bytes,
							  payload_size - offset);
		bool continues = index + 1 < slots_required;

		memcpy(queue_payload(slot), payload + offset, chunk_size);
		lengths[slot] = (uint32) chunk_size |
			(continues ? CITRACER_CHUNK_CONTINUES : 0);
		shared_queue->tail = (slot + 1) % shared_queue->queue_slots;
		shared_queue->depth++;
		offset += chunk_size;
	}
	shared_queue->queued_events++;
	shared_queue->enqueued++;
	if (shared_queue->depth > shared_queue->high_watermark)
		shared_queue->high_watermark = shared_queue->depth;
	if (shared_queue->capture_window_active &&
		shared_queue->depth > shared_queue->capture_window_peak_queue_depth)
		shared_queue->capture_window_peak_queue_depth = shared_queue->depth;
}

static void
wake_writer(int writer_proc_number, int writer_pid)
{
	PGPROC *writer_proc;

	if (writer_proc_number == INVALID_PROC_NUMBER || writer_pid <= 0)
		return;
	writer_proc = ProcNumberGetProc(writer_proc_number);
	/* A PID match prevents signaling a PGPROC slot reused after worker restart. */
	if (writer_proc != NULL && writer_proc->pid == writer_pid)
		SetLatch(&writer_proc->procLatch);
}

void
citracer_queue_register_writer(int proc_number, int pid)
{
	if (shared_queue == NULL || queue_lock == NULL)
		ereport(ERROR, (errmsg("citracer shared queue is unavailable")));

	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	shared_queue->writer_proc_number = proc_number;
	shared_queue->writer_pid = pid;
	LWLockRelease(queue_lock);

	citracer_fast_instr_calibrate();
}

void
citracer_queue_unregister_writer(int proc_number, int pid)
{
	if (shared_queue == NULL || queue_lock == NULL)
		return;

	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	if (shared_queue->writer_proc_number == proc_number &&
		shared_queue->writer_pid == pid)
	{
		shared_queue->writer_proc_number = INVALID_PROC_NUMBER;
		shared_queue->writer_pid = 0;
	}
	LWLockRelease(queue_lock);
}

void
citracer_queue_record_oversize_drop(void)
{
	if (shared_queue == NULL || queue_lock == NULL)
		return;
	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	shared_queue->dropped_oversize++;
	LWLockRelease(queue_lock);
}

bool
citracer_dequeue_event(char *payload, Size payload_capacity, Size *payload_size)
{
	uint32 slot;
	uint32 chunks = 0;
	uint32 *lengths;
	Size total_size = 0;
	bool complete = false;
	int waiter_proc_number = INVALID_PROC_NUMBER;
	int waiter_pid = 0;

	if (shared_queue == NULL || queue_lock == NULL)
		return false;

	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	if (shared_queue->depth == 0)
	{
		LWLockRelease(queue_lock);
		return false;
	}

	lengths = queue_lengths();
	slot = shared_queue->head;
	while (chunks < shared_queue->depth)
	{
		uint32 encoded_length = lengths[slot];
		uint32 length = encoded_length & CITRACER_CHUNK_LENGTH_MASK;

		if (length == 0 || length > shared_queue->event_bytes)
		{
			shared_queue->dropped_unavailable++;
			LWLockRelease(queue_lock);
			return false;
		}
		if ((Size) length > payload_capacity - total_size)
		{
			shared_queue->dropped_unavailable++;
			LWLockRelease(queue_lock);
			return false;
		}
		total_size += (Size) length;
		chunks++;
		complete = (encoded_length & CITRACER_CHUNK_CONTINUES) == 0;
		if (complete)
			break;
		slot = (slot + 1) % shared_queue->queue_slots;
	}
	if (!complete)
	{
		shared_queue->dropped_unavailable++;
		LWLockRelease(queue_lock);
		return false;
	}

	total_size = 0;
	while (chunks-- > 0)
	{
		uint32 length;

		slot = shared_queue->head;
		length = lengths[slot] & CITRACER_CHUNK_LENGTH_MASK;
		memcpy(payload + total_size, queue_payload(slot), length);
		total_size += (Size) length;
		lengths[slot] = 0;
		shared_queue->head = (slot + 1) % shared_queue->queue_slots;
		shared_queue->depth--;
	}
	shared_queue->dequeued++;
	if (shared_queue->queued_events > 0)
		shared_queue->queued_events--;
	if (shared_queue->waiter_proc_number != INVALID_PROC_NUMBER)
	{
		waiter_proc_number = shared_queue->waiter_proc_number;
		waiter_pid = shared_queue->waiter_pid;
		shared_queue->waiter_proc_number = INVALID_PROC_NUMBER;
		shared_queue->waiter_pid = 0;
	}
	LWLockRelease(queue_lock);
	if (waiter_proc_number != INVALID_PROC_NUMBER)
		wake_writer(waiter_proc_number, waiter_pid);
	*payload_size = total_size;
	return true;
}

void
citracer_queue_stats(CitracerQueueStats *stats)
{
	MemSet(stats, 0, sizeof(*stats));
	if (shared_queue == NULL || queue_lock == NULL)
		return;

	LWLockAcquire(queue_lock, LW_SHARED);
	stats->queue_started_at = shared_queue->queue_started_at;
	stats->queue_slots = shared_queue->queue_slots;
	stats->event_bytes = shared_queue->event_bytes;
	stats->depth = shared_queue->depth;
	stats->queued_events = shared_queue->queued_events;
	stats->high_watermark = shared_queue->high_watermark;
	stats->capture_peak_depth = shared_queue->capture_window_peak_queue_depth;
	stats->enqueued = shared_queue->enqueued;
	stats->dequeued = shared_queue->dequeued;
	stats->persisted = shared_queue->persisted;
	stats->batches_written = shared_queue->batches_written;
	stats->dropped_full = shared_queue->dropped_full;
	stats->dropped_oversize = shared_queue->dropped_oversize;
	stats->dropped_unavailable = shared_queue->dropped_unavailable;
	stats->write_failures = shared_queue->write_failures;
	stats->events_lost_on_write = shared_queue->events_lost_on_write;
	stats->target_enqueue_waits = shared_queue->target_enqueue_waits;
	stats->target_enqueue_wait_ms = shared_queue->target_enqueue_wait_ms;
	stats->target_enqueue_timeouts = shared_queue->target_enqueue_timeouts;
	stats->dropped_window_budget = shared_queue->dropped_window_budget;
	stats->dropped_window_closed = shared_queue->dropped_window_closed;
	stats->dropped_spool_guard = shared_queue->dropped_spool_guard;
	stats->spool_guard_trips = shared_queue->spool_guard_trips;
	stats->spool_guard_active = shared_queue->spool_guard_active;
	stats->last_flush_at = shared_queue->last_flush_at;
	LWLockRelease(queue_lock);
}

void
citracer_queue_record_persisted(uint64 event_count, TimestampTz flushed_at)
{
	if (shared_queue == NULL || queue_lock == NULL)
		return;
	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	shared_queue->persisted += event_count;
	shared_queue->batches_written++;
	shared_queue->last_flush_at = flushed_at;
	LWLockRelease(queue_lock);
}

void
citracer_queue_record_write_failure(uint64 event_count)
{
	if (shared_queue == NULL || queue_lock == NULL)
		return;
	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	shared_queue->write_failures++;
	shared_queue->events_lost_on_write += event_count;
	LWLockRelease(queue_lock);
}

void
citracer_queue_trip_spool_guard(void)
{
	uint32 *lengths;
	uint32 index;

	if (shared_queue == NULL || queue_lock == NULL)
		return;
	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	if (!shared_queue->spool_guard_active)
		shared_queue->spool_guard_trips++;
	shared_queue->spool_guard_active = true;
	shared_queue->dropped_spool_guard += shared_queue->queued_events;
	lengths = queue_lengths();
	for (index = 0; index < shared_queue->queue_slots; index++)
		lengths[index] = 0;
	shared_queue->head = shared_queue->tail;
	shared_queue->depth = 0;
	shared_queue->queued_events = 0;
	if (shared_queue->capture_window_active)
	{
		shared_queue->capture_window_budget_exhausted = true;
		strlcpy(shared_queue->capture_window_stop_reason, "spool_guard",
				sizeof(shared_queue->capture_window_stop_reason));
	}
	update_fast_flags_locked();
	LWLockRelease(queue_lock);
}

void
citracer_queue_clear_spool_guard(void)
{
	if (shared_queue == NULL || queue_lock == NULL)
		return;
	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	shared_queue->spool_guard_active = false;
	update_fast_flags_locked();
	LWLockRelease(queue_lock);
}

bool
citracer_capture_window_snapshot(CitracerCaptureWindow *window)
{
	bool active;

	MemSet(window, 0, sizeof(*window));
	if (shared_queue == NULL || queue_lock == NULL)
		return false;

	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	if (shared_queue->capture_window_active &&
		shared_queue->capture_window_expires_at <= GetCurrentTimestamp())
		capture_window_clear();
	capture_window_copy(window);
	active = window->active && !window->budget_exhausted;
	LWLockRelease(queue_lock);
	return active;
}

bool
citracer_capture_window_admit_event(uint64 generation, Size payload_size)
{
	TimestampTz now;
	bool admitted = false;

	if (shared_queue == NULL || queue_lock == NULL)
		return false;
	now = GetCurrentTimestamp();
	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	if (shared_queue->capture_window_active &&
		shared_queue->capture_window_expires_at <= now)
		capture_window_clear();
	if (!shared_queue->capture_window_active ||
		shared_queue->capture_window_generation != generation ||
		shared_queue->capture_window_budget_exhausted)
	{
		if (shared_queue->capture_window_budget_exhausted)
			shared_queue->dropped_window_budget++;
		else
			shared_queue->dropped_window_closed++;
	}
	else if (shared_queue->capture_window_admitted_events + 1 >
			 shared_queue->capture_window_max_events ||
			 (uint64) payload_size >
			 shared_queue->capture_window_max_bytes -
			 shared_queue->capture_window_admitted_bytes)
	{
		shared_queue->capture_window_budget_exhausted = true;
		shared_queue->dropped_window_budget++;
		strlcpy(shared_queue->capture_window_stop_reason, "window_budget",
				sizeof(shared_queue->capture_window_stop_reason));
		update_fast_flags_locked();
	}
	else
	{
		shared_queue->capture_window_admitted_events++;
		shared_queue->capture_window_admitted_bytes += (uint64) payload_size;
		admitted = true;
	}
	LWLockRelease(queue_lock);
	return admitted;
}

void
citracer_capture_window_start(const char *capture_id, int ttl_seconds,
							  bool include_untraced,
							  bool include_citus_internal,
							  CitracerCaptureWindow *window)
{
	TimestampTz now;

	if (shared_queue == NULL || queue_lock == NULL)
		ereport(ERROR, (errmsg("citracer shared memory is unavailable")));

	now = GetCurrentTimestamp();
	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	if (shared_queue->capture_window_active &&
		shared_queue->capture_window_expires_at > now &&
		strcmp(shared_queue->capture_window_id, capture_id) != 0)
	{
		char active_id[CITRACER_CAPTURE_ID_MAX + 1];

		strlcpy(active_id, shared_queue->capture_window_id, sizeof(active_id));
		LWLockRelease(queue_lock);
		ereport(ERROR,
				(errmsg("another citracer capture window is active"),
				 errdetail("Active capture ID is %s.", active_id)));
	}
	shared_queue->capture_window_active = true;
	shared_queue->capture_window_include_untraced = include_untraced;
	shared_queue->capture_window_include_citus_internal = include_citus_internal;
	shared_queue->capture_window_budget_exhausted = false;
	shared_queue->capture_window_generation++;
	shared_queue->capture_window_peak_queue_depth = shared_queue->depth;
	shared_queue->capture_window_admitted_events = 0;
	shared_queue->capture_window_admitted_bytes = 0;
	shared_queue->capture_window_max_events = (uint64) citracer_max_window_events;
	shared_queue->capture_window_max_bytes = (uint64) citracer_max_window_bytes;
	shared_queue->capture_window_started_at = now;
	shared_queue->capture_window_expires_at =
		now + ((TimestampTz) ttl_seconds * USECS_PER_SEC);
	strlcpy(shared_queue->capture_window_id, capture_id,
			sizeof(shared_queue->capture_window_id));
	shared_queue->capture_window_stop_reason[0] = '\0';
	update_fast_flags_locked();
	capture_window_copy(window);
	LWLockRelease(queue_lock);
}

bool
citracer_capture_window_stop(const char *capture_id, CitracerCaptureWindow *window)
{
	bool stopped = false;
	int writer_proc_number = INVALID_PROC_NUMBER;
	int writer_pid = 0;

	MemSet(window, 0, sizeof(*window));
	if (shared_queue == NULL || queue_lock == NULL)
		return false;

	LWLockAcquire(queue_lock, LW_EXCLUSIVE);
	if (shared_queue->capture_window_active &&
		strcmp(shared_queue->capture_window_id, capture_id) == 0)
	{
		capture_window_copy(window);
		capture_window_clear();
		window->active = false;
		stopped = true;
	}
	else
		capture_window_copy(window);
	writer_proc_number = shared_queue->writer_proc_number;
	writer_pid = shared_queue->writer_pid;
	LWLockRelease(queue_lock);
	/* Wake background writer so queued events and status file flush immediately. */
	wake_writer(writer_proc_number, writer_pid);
	return stopped;
}

static void
capture_window_copy(CitracerCaptureWindow *window)
{
	window->active = shared_queue->capture_window_active &&
		!shared_queue->capture_window_budget_exhausted;
	window->include_untraced = shared_queue->capture_window_include_untraced;
	window->include_citus_internal =
		shared_queue->capture_window_include_citus_internal;
	window->budget_exhausted = shared_queue->capture_window_budget_exhausted;
	window->generation = shared_queue->capture_window_generation;
	window->peak_queue_depth = shared_queue->capture_window_peak_queue_depth;
	window->admitted_events = shared_queue->capture_window_admitted_events;
	window->admitted_bytes = shared_queue->capture_window_admitted_bytes;
	window->max_events = shared_queue->capture_window_max_events;
	window->max_bytes = shared_queue->capture_window_max_bytes;
	window->started_at = shared_queue->capture_window_started_at;
	window->expires_at = shared_queue->capture_window_expires_at;
	strlcpy(window->stop_reason, shared_queue->capture_window_stop_reason,
			sizeof(window->stop_reason));
	strlcpy(window->capture_id, shared_queue->capture_window_id,
			sizeof(window->capture_id));
}

static void
capture_window_clear(void)
{
	shared_queue->capture_window_active = false;
	shared_queue->capture_window_include_untraced = false;
	shared_queue->capture_window_include_citus_internal = false;
	shared_queue->capture_window_budget_exhausted = false;
	shared_queue->capture_window_admitted_events = 0;
	shared_queue->capture_window_peak_queue_depth = 0;
	shared_queue->capture_window_admitted_bytes = 0;
	shared_queue->capture_window_max_events = 0;
	shared_queue->capture_window_max_bytes = 0;
	shared_queue->capture_window_started_at = 0;
	shared_queue->capture_window_expires_at = 0;
	shared_queue->capture_window_stop_reason[0] = '\0';
	shared_queue->capture_window_id[0] = '\0';
	update_fast_flags_locked();
}

static Size
queue_header_size(void)
{
	return MAXALIGN(sizeof(CitracerSharedQueue));
}

static Size
queue_lengths_size(void)
{
	return MAXALIGN(mul_size(sizeof(uint32), (Size) citracer_queue_slots));
}

static Size
queue_shared_size(void)
{
	return add_size(add_size(queue_header_size(), queue_lengths_size()),
					mul_size((Size) citracer_queue_slots,
							 (Size) citracer_queue_event_bytes));
}

static uint32 *
queue_lengths(void)
{
	return (uint32 *) ((char *) shared_queue + queue_header_size());
}

static char *
queue_payload(uint32 slot)
{
	return (char *) shared_queue + queue_header_size() + queue_lengths_size() +
		((Size) slot * shared_queue->event_bytes);
}
