#include "postgres.h"

#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <sys/stat.h>
#include <sys/statvfs.h>
#include <unistd.h>

#include "miscadmin.h"
#include "postmaster/bgworker.h"
#include "storage/fd.h"
#include "storage/ipc.h"
#include "storage/latch.h"
#include "storage/procnumber.h"
#include "storage/procsignal.h"
#include "tcop/tcopprot.h"
#include "utils/guc.h"
#include "utils/timestamp.h"
#include "utils/wait_classes.h"

#include "citracer_pg.h"

PGDLLEXPORT void citracer_background_worker_main(Datum main_arg);

static volatile sig_atomic_t got_sigterm = false;
static volatile sig_atomic_t got_sighup = false;
static uint64 batch_sequence = 0;
static bool spool_cache_valid = false;
static uint64 cached_spool_bytes = 0;
static uint64 cached_spool_files = 0;
static TimestampTz last_spool_scan_at = 0;
static TimestampTz last_statvfs_at = 0;
static char *batch_write_buffer = NULL;
static Size batch_write_capacity = 0;

static void citracer_sigterm(SIGNAL_ARGS);
static void citracer_sighup(SIGNAL_ARGS);
static void citracer_background_worker_shutdown(int code, Datum arg);
static uint64 flush_one_batch(char *buffer, Size buffer_capacity);
static bool spool_has_capacity(bool force_rescan);
static bool is_published_batch(const char *name);
static bool is_temporary_batch(const char *name);
static bool write_all(int file_descriptor, const char *payload, Size payload_size);
static void write_status_file(void);
static double timestamp_to_unix_seconds(TimestampTz value);

void
citracer_register_background_worker(void)
{
	BackgroundWorker worker;

	MemSet(&worker, 0, sizeof(worker));
	worker.bgw_flags = BGWORKER_SHMEM_ACCESS;
	worker.bgw_start_time = BgWorkerStart_ConsistentState;
	worker.bgw_restart_time = 1;
	strlcpy(worker.bgw_library_name, "citracer_pg", BGW_MAXLEN);
	strlcpy(worker.bgw_function_name, "citracer_background_worker_main", BGW_MAXLEN);
	strlcpy(worker.bgw_name, "citracer plan spool writer", BGW_MAXLEN);
	strlcpy(worker.bgw_type, "citracer plan spool writer", BGW_MAXLEN);
	worker.bgw_main_arg = (Datum) 0;
	worker.bgw_notify_pid = 0;
	RegisterBackgroundWorker(&worker);
}

void
citracer_background_worker_main(Datum main_arg)
{
	char *buffer;
	Size buffer_capacity;

	(void) main_arg;
	pqsignal(SIGTERM, citracer_sigterm);
	pqsignal(SIGHUP, citracer_sighup);
	BackgroundWorkerUnblockSignals();
	before_shmem_exit(citracer_background_worker_shutdown, (Datum) 0);
	citracer_queue_register_writer(MyProcNumber, MyProcPid);
	buffer_capacity = (Size) Max(citracer_queue_event_bytes, citracer_max_plan_bytes);
	buffer = palloc(buffer_capacity);

	while (!got_sigterm)
	{
		int latch_result;

		if (got_sighup)
		{
			Size required_capacity;

			got_sighup = false;
			ProcessConfigFile(PGC_SIGHUP);
			required_capacity = (Size) Max(citracer_queue_event_bytes,
											 citracer_max_plan_bytes);
			/* Never advertise a reloadable GUC as allocated buffer capacity. */
			if (required_capacity > buffer_capacity)
			{
				buffer = repalloc(buffer, required_capacity);
				buffer_capacity = required_capacity;
			}
		}
		while (!got_sigterm && flush_one_batch(buffer, buffer_capacity) > 0)
			CHECK_FOR_INTERRUPTS();
		write_status_file();

		latch_result = WaitLatch(MyLatch,
							 WL_LATCH_SET | WL_TIMEOUT | WL_EXIT_ON_PM_DEATH,
							 citracer_flush_interval_ms,
							 PG_WAIT_EXTENSION);
		ResetLatch(MyLatch);
		if (latch_result & WL_POSTMASTER_DEATH)
			proc_exit(1);
		if ((latch_result & WL_LATCH_SET) && !got_sigterm &&
			citracer_flush_coalesce_ms > 0)
		{
			CitracerQueueStats stats;
			int coalesce_result;

			citracer_queue_stats(&stats);
			if (stats.depth == 0)
				continue;
			coalesce_result = WaitLatch(MyLatch,
									  WL_LATCH_SET | WL_TIMEOUT | WL_EXIT_ON_PM_DEATH,
									  citracer_flush_coalesce_ms,
									  PG_WAIT_EXTENSION);
			ResetLatch(MyLatch);
			if (coalesce_result & WL_POSTMASTER_DEATH)
				proc_exit(1);
		}
	}

	while (flush_one_batch(buffer, buffer_capacity) > 0)
		;
	write_status_file();
	proc_exit(0);
}

static void
citracer_background_worker_shutdown(int code, Datum arg)
{
	(void) code;
	(void) arg;
	citracer_queue_unregister_writer(MyProcNumber, MyProcPid);
}

static uint64
flush_one_batch(char *buffer, Size buffer_capacity)
{
	char temporary_path[MAXPGPATH];
	char final_path[MAXPGPATH];
	TimestampTz now;
	uint64 sequence;
	uint64 event_count = 0;
	Size batch_len = 0;
	int file_descriptor;

	if (citracer_spool_directory == NULL || citracer_spool_directory[0] == '\0')
		return 0;

	{
		CitracerQueueStats stats;
		citracer_queue_stats(&stats);
		if (stats.depth == 0)
		{
			/* Recheck only while tripped so cleanup can restore capture. */
			if (stats.spool_guard_active && spool_has_capacity(true))
				citracer_queue_clear_spool_guard();
			return 0;
		}
	}
	if (!spool_has_capacity(false))
	{
		citracer_queue_trip_spool_guard();
		return 0;
	}
	citracer_queue_clear_spool_guard();

	/* Gather up to citracer_batch_events into one contiguous write buffer. */
	while (event_count < (uint64) citracer_batch_events)
	{
		Size payload_size = 0;
		Size needed;

		if (!citracer_dequeue_event(buffer, buffer_capacity, &payload_size))
			break;
		needed = batch_len + payload_size;
		if (needed > batch_write_capacity)
		{
			Size new_cap = batch_write_capacity == 0 ?
				Max((Size) (256 * 1024), needed) : batch_write_capacity;
			char *grown;

			while (new_cap < needed)
				new_cap *= 2;
			grown = batch_write_buffer == NULL ?
				(char *) malloc(new_cap) :
				(char *) realloc(batch_write_buffer, new_cap);
			if (grown == NULL)
			{
				citracer_queue_record_write_failure(event_count + 1);
				return 0;
			}
			batch_write_buffer = grown;
			batch_write_capacity = new_cap;
		}
		memcpy(batch_write_buffer + batch_len, buffer, payload_size);
		batch_len += payload_size;
		event_count++;
	}

	if (event_count == 0)
		return 0;

	now = GetCurrentTimestamp();
	sequence = ++batch_sequence;
	if (snprintf(temporary_path, sizeof(temporary_path),
				 "%s/.citracer-batch-%d-" INT64_FORMAT "-" UINT64_FORMAT ".tmp",
				 citracer_spool_directory, MyProcPid, (int64) now, sequence) >=
		(int) sizeof(temporary_path) ||
		snprintf(final_path, sizeof(final_path),
				 "%s/citracer-batch-%d-" INT64_FORMAT "-" UINT64_FORMAT ".jsonl",
				 citracer_spool_directory, MyProcPid, (int64) now, sequence) >=
		(int) sizeof(final_path))
	{
		citracer_queue_record_write_failure(event_count);
		return 0;
	}

	file_descriptor = OpenTransientFilePerm(temporary_path,
										O_WRONLY | O_CREAT | O_EXCL | PG_BINARY,
										S_IRUSR | S_IWUSR | S_IRGRP);
	if (file_descriptor < 0)
	{
		citracer_queue_record_write_failure(event_count);
		return 0;
	}
	if (fchmod(file_descriptor, S_IRUSR | S_IWUSR | S_IRGRP) != 0)
	{
		int save_errno = errno;
		CloseTransientFile(file_descriptor);
		unlink(temporary_path);
		errno = save_errno;
		citracer_queue_record_write_failure(event_count);
		return 0;
	}
	if (!write_all(file_descriptor, batch_write_buffer, batch_len))
	{
		int save_errno = errno;
		CloseTransientFile(file_descriptor);
		unlink(temporary_path);
		errno = save_errno;
		citracer_queue_record_write_failure(event_count);
		return 0;
	}
	if (citracer_spool_fsync && pg_fsync(file_descriptor) != 0)
	{
		int save_errno = errno;
		CloseTransientFile(file_descriptor);
		unlink(temporary_path);
		errno = save_errno;
		citracer_queue_record_write_failure(event_count);
		return 0;
	}
	if (CloseTransientFile(file_descriptor) != 0 ||
		rename(temporary_path, final_path) != 0)
	{
		int save_errno = errno;
		unlink(temporary_path);
		errno = save_errno;
		citracer_queue_record_write_failure(event_count);
		return 0;
	}

	if (spool_cache_valid)
	{
		cached_spool_bytes += (uint64) batch_len;
		cached_spool_files++;
	}
	citracer_queue_record_persisted(event_count, GetCurrentTimestamp());
	return event_count;
}

static bool
spool_has_capacity(bool force_rescan)
{
	DIR *directory;
	struct dirent *entry;
	struct stat file_status;
	struct statvfs filesystem_status;
	char path[MAXPGPATH];
	uint64 spool_bytes = 0;
	uint64 spool_files = 0;
	uint64 write_reserve = (uint64) citracer_queue_slots *
		(uint64) citracer_queue_event_bytes;
	uint64 max_bytes = (uint64) citracer_spool_max_bytes;
	uint64 free_bytes;
	TimestampTz now = GetCurrentTimestamp();
	bool need_dir_scan = force_rescan || !spool_cache_valid ||
		(now - last_spool_scan_at) >= (2 * USECS_PER_SEC) ||
		cached_spool_files >= (uint64) citracer_spool_max_files ||
		write_reserve > max_bytes ||
		cached_spool_bytes > max_bytes - write_reserve;

	if (need_dir_scan)
	{
		directory = opendir(citracer_spool_directory);
		if (directory == NULL)
		{
			spool_cache_valid = false;
			return false;
		}
		while ((entry = readdir(directory)) != NULL)
		{
			if (!is_published_batch(entry->d_name) &&
				!is_temporary_batch(entry->d_name))
				continue;
			if (snprintf(path, sizeof(path), "%s/%s", citracer_spool_directory,
						 entry->d_name) >= (int) sizeof(path) || stat(path, &file_status) != 0)
			{
				closedir(directory);
				spool_cache_valid = false;
				return false;
			}
			if (file_status.st_size > 0 &&
				(uint64) file_status.st_size > max_bytes - spool_bytes)
			{
				closedir(directory);
				spool_cache_valid = false;
				return false;
			}
			if (file_status.st_size > 0)
				spool_bytes += (uint64) file_status.st_size;
			spool_files++;
			if (spool_files >= (uint64) citracer_spool_max_files ||
				write_reserve > max_bytes - spool_bytes)
			{
				closedir(directory);
				spool_cache_valid = false;
				return false;
			}
		}
		closedir(directory);
		cached_spool_bytes = spool_bytes;
		cached_spool_files = spool_files;
		last_spool_scan_at = now;
		spool_cache_valid = true;
	}

	if (force_rescan || need_dir_scan ||
		(now - last_statvfs_at) >= USECS_PER_SEC)
	{
		if (statvfs(citracer_spool_directory, &filesystem_status) != 0)
		{
			spool_cache_valid = false;
			return false;
		}
		free_bytes = (uint64) filesystem_status.f_bavail *
			(uint64) filesystem_status.f_frsize;
		if (free_bytes < write_reserve ||
			free_bytes - write_reserve < (uint64) citracer_spool_min_free_bytes)
		{
			spool_cache_valid = false;
			return false;
		}
		last_statvfs_at = now;
	}
	return true;
}

static bool
is_temporary_batch(const char *name)
{
	const char *suffix = ".tmp";
	Size name_length = strlen(name);
	Size suffix_length = strlen(suffix);

	return strncmp(name, ".citracer-batch-", strlen(".citracer-batch-")) == 0 &&
		name_length > suffix_length &&
		strcmp(name + name_length - suffix_length, suffix) == 0;
}

static bool
is_published_batch(const char *name)
{
	const char *suffix = ".jsonl";
	Size name_length = strlen(name);
	Size suffix_length = strlen(suffix);

	return strncmp(name, "citracer-batch-", strlen("citracer-batch-")) == 0 &&
		name_length > suffix_length &&
		strcmp(name + name_length - suffix_length, suffix) == 0;
}

static bool
write_all(int file_descriptor, const char *payload, Size payload_size)
{
	Size written = 0;

	while (written < payload_size)
	{
		ssize_t result = write(file_descriptor, payload + written,
							   payload_size - written);
		if (result < 0 && errno == EINTR)
			continue;
		if (result <= 0)
			return false;
		written += (Size) result;
	}
	return true;
}

static void
write_status_file(void)
{
	char temporary_path[MAXPGPATH];
	char final_path[MAXPGPATH];
	StringInfoData output;
	CitracerQueueStats stats;
	int file_descriptor;

	if (citracer_spool_directory == NULL || citracer_spool_directory[0] == '\0')
		return;
	if (snprintf(temporary_path, sizeof(temporary_path),
				 "%s/.citracer-status.tmp", citracer_spool_directory) >=
		(int) sizeof(temporary_path) ||
		snprintf(final_path, sizeof(final_path),
				 "%s/citracer-status.json", citracer_spool_directory) >=
		(int) sizeof(final_path))
		return;

	citracer_queue_stats(&stats);
	initStringInfo(&output);
	appendStringInfo(&output,
					 "{\"schema_version\":4,\"sampled_at_unix\":%.6f,"
					 "\"queue_started_at_unix\":%.6f,"
					 "\"queue_slots\":%u,\"event_bytes\":%u,\"depth\":%u,"
					 "\"queued_events\":%u,\"capture_peak_depth\":%u,"
					 "\"high_watermark\":%u,\"enqueued\":" UINT64_FORMAT ","
					 "\"dequeued\":" UINT64_FORMAT ",\"persisted\":" UINT64_FORMAT ","
					 "\"batches_written\":" UINT64_FORMAT ","
					 "\"dropped_full\":" UINT64_FORMAT ","
					 "\"dropped_oversize\":" UINT64_FORMAT ","
					 "\"dropped_unavailable\":" UINT64_FORMAT ","
					 "\"write_failures\":" UINT64_FORMAT ","
					 "\"events_lost_on_write\":" UINT64_FORMAT ","
					 "\"target_enqueue_waits\":" UINT64_FORMAT ","
					 "\"target_enqueue_wait_ms\":" UINT64_FORMAT ","
					 "\"target_enqueue_timeouts\":" UINT64_FORMAT ","
					 "\"dropped_window_budget\":" UINT64_FORMAT ","
					 "\"dropped_window_closed\":" UINT64_FORMAT ","
					 "\"dropped_spool_guard\":" UINT64_FORMAT ","
					 "\"spool_guard_trips\":" UINT64_FORMAT ","
					 "\"spool_guard_active\":%s,"
					 "\"last_flush_at_unix\":",
					 timestamp_to_unix_seconds(GetCurrentTimestamp()),
					 timestamp_to_unix_seconds(stats.queue_started_at),
					 stats.queue_slots, stats.event_bytes, stats.depth,
					 stats.queued_events, stats.capture_peak_depth,
					 stats.high_watermark, stats.enqueued, stats.dequeued,
					 stats.persisted, stats.batches_written, stats.dropped_full,
					 stats.dropped_oversize, stats.dropped_unavailable,
					 stats.write_failures, stats.events_lost_on_write,
					 stats.target_enqueue_waits, stats.target_enqueue_wait_ms,
					 stats.target_enqueue_timeouts,
					 stats.dropped_window_budget, stats.dropped_window_closed,
					 stats.dropped_spool_guard, stats.spool_guard_trips,
					 stats.spool_guard_active ? "true" : "false");
	if (stats.last_flush_at == 0)
		appendStringInfoString(&output, "null}\n");
	else
		appendStringInfo(&output, "%.6f}\n",
						 timestamp_to_unix_seconds(stats.last_flush_at));

	file_descriptor = OpenTransientFilePerm(temporary_path,
										O_WRONLY | O_CREAT | O_EXCL | PG_BINARY,
										S_IRUSR | S_IWUSR | S_IRGRP);
	if (file_descriptor < 0 && errno == EEXIST)
	{
		unlink(temporary_path);
		file_descriptor = OpenTransientFilePerm(
			temporary_path, O_WRONLY | O_CREAT | O_EXCL | PG_BINARY,
			S_IRUSR | S_IWUSR | S_IRGRP);
	}
	if (file_descriptor < 0)
		goto cleanup;
	if (fchmod(file_descriptor, S_IRUSR | S_IWUSR | S_IRGRP) != 0)
	{
		CloseTransientFile(file_descriptor);
		unlink(temporary_path);
		goto cleanup;
	}
	if (!write_all(file_descriptor, output.data, output.len))
	{
		CloseTransientFile(file_descriptor);
		unlink(temporary_path);
		goto cleanup;
	}
	if (CloseTransientFile(file_descriptor) != 0 ||
		rename(temporary_path, final_path) != 0)
		unlink(temporary_path);

cleanup:
	/* This worker has no transaction context to reclaim periodic allocations. */
	pfree(output.data);
}

static void
citracer_sigterm(SIGNAL_ARGS)
{
	int save_errno = errno;
	got_sigterm = true;
	SetLatch(MyLatch);
	errno = save_errno;
}

static void
citracer_sighup(SIGNAL_ARGS)
{
	int save_errno = errno;
	got_sighup = true;
	SetLatch(MyLatch);
	errno = save_errno;
}

static double
timestamp_to_unix_seconds(TimestampTz value)
{
	pg_time_t whole_seconds = timestamptz_to_time_t(value);
	TimestampTz whole_timestamp = time_t_to_timestamptz(whole_seconds);
	return (double) whole_seconds +
		(double) (value - whole_timestamp) / 1000000.0;
}
