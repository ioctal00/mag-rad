#include "postgres.h"

#include <time.h>
#include <stdio.h>
#include <unistd.h>

#include "utils/memutils.h"
#include "utils/timestamp.h"

#include "citracer_pg.h"

static void
append_clock_identity(StringInfo output)
{
	static bool sampled = false;
	static char boot_id[40] = "";
	static char clock_namespace[80] = "";

	if (!sampled)
	{
		FILE *file = fopen("/proc/sys/kernel/random/boot_id", "r");
		ssize_t length;

		if (file != NULL)
		{
			if (fgets(boot_id, sizeof(boot_id), file) == NULL)
				boot_id[0] = '\0';
			fclose(file);
			boot_id[strcspn(boot_id, "\n")] = '\0';
			if (strlen(boot_id) != 36 || strspn(boot_id, "0123456789abcdef-") != 36)
				boot_id[0] = '\0';
		}
		length = readlink("/proc/self/ns/time", clock_namespace, sizeof(clock_namespace) - 1);
		if (length > 0 && length < (ssize_t) sizeof(clock_namespace) - 1)
		{
			clock_namespace[length] = '\0';
			if (strncmp(clock_namespace, "time:[", 6) != 0 ||
				strspn(clock_namespace, "time:[]0123456789") != (Size) length)
				clock_namespace[0] = '\0';
		}
		else
			clock_namespace[0] = '\0';
		sampled = true;
	}
	if (boot_id[0] != '\0')
		appendStringInfo(output, "\"clock_boot_id\":\"%s\",", boot_id);
	else
		appendStringInfoString(output, "\"clock_boot_id\":null,");
	if (clock_namespace[0] != '\0')
		appendStringInfo(output, "\"clock_namespace\":\"%s\",", clock_namespace);
	else
		appendStringInfoString(output, "\"clock_namespace\":null,");
}

static bool
sample_boundary(CitracerExecutorBoundary *boundary)
{
	struct timespec before;
	struct timespec after;
	uint64 before_ns;
	uint64 after_ns;

	if (clock_gettime(CLOCK_MONOTONIC, &before) != 0)
		return false;
	boundary->wall = GetCurrentTimestamp();
	if (clock_gettime(CLOCK_MONOTONIC, &after) != 0)
		return false;
	before_ns = (uint64) before.tv_sec * UINT64CONST(1000000000) + before.tv_nsec;
	after_ns = (uint64) after.tv_sec * UINT64CONST(1000000000) + after.tv_nsec;
	if (after_ns < before_ns)
		return false;
	/* The wall sample lies inside this monotonic bracket, not at its midpoint. */
	boundary->monotonic_ns = before_ns + (after_ns - before_ns) / 2;
	boundary->uncertainty_ms = (after_ns - before_ns) / 2000000.0 + 0.001;
	boundary->valid = true;
	return true;
}

int
citracer_executor_segment_start(CitracerExecutorTiming *timing, bool is_finish)
{
	CitracerExecutorSegment *segment;
	int index;

	if (timing == NULL || !timing->enabled)
		return -1;
	timing->call_count++;
	if (timing->count == timing->capacity &&
		timing->capacity < CITRACER_MAX_EXECUTOR_SEGMENTS)
	{
		uint32 capacity = timing->capacity == 0 ? 16 :
			Min(timing->capacity * 2, CITRACER_MAX_EXECUTOR_SEGMENTS);
		CitracerExecutorSegment *segments = MemoryContextAllocExtended(
			timing->memory_context, sizeof(*segments) * capacity, MCXT_ALLOC_NO_OOM);

		/* Telemetry allocation failure must not abort the SQL statement. */
		if (segments != NULL)
		{
			if (timing->count > 0)
				memcpy(segments, timing->segments, sizeof(*segments) * timing->count);
			if (timing->segments != NULL)
				pfree(timing->segments);
			timing->segments = segments;
			timing->capacity = capacity;
		}
	}
	if (timing->count == timing->capacity)
	{
		timing->dropped_segment_count++;
		timing->failed = true;
		return -1;
	}
	index = timing->count++;
	segment = &timing->segments[index];
	MemSet(segment, 0, sizeof(*segment));
	segment->call_index = timing->call_count;
	segment->is_finish = is_finish;
	if (!sample_boundary(&segment->start))
		timing->failed = true;
	return index;
}

void
citracer_executor_segment_end(CitracerExecutorTiming *timing, int index,
							 bool aborted)
{
	CitracerExecutorSegment *segment;

	if (timing == NULL || index < 0 || (uint32) index >= timing->count)
		return;
	segment = &timing->segments[index];
	if (segment->ended)
	{
		timing->failed = true;
		return;
	}
	if (!sample_boundary(&segment->end) ||
		!segment->start.valid ||
		segment->end.monotonic_ns < segment->start.monotonic_ns)
		timing->failed = true;
	segment->ended = true;
	segment->aborted = aborted;
	if (aborted)
		timing->failed = true;
}

static double
unix_seconds(TimestampTz timestamp)
{
	return timestamp / 1000000.0 +
		(POSTGRES_EPOCH_JDATE - UNIX_EPOCH_JDATE) * SECS_PER_DAY;
}

static void
append_boundary(StringInfo output, const char *side,
				const CitracerExecutorBoundary *boundary)
{
	if (!boundary->valid)
	{
		appendStringInfo(output,
			"\"%s_at_unix\":null,\"%s_monotonic_ns\":null,"
			"\"%s_boundary_uncertainty_ms\":null",
			strcmp(side, "start") == 0 ? "started" : "finished", side, side);
		return;
	}
	appendStringInfo(output,
		"\"%s_at_unix\":%.6f,\"%s_monotonic_ns\":" UINT64_FORMAT ","
		"\"%s_boundary_uncertainty_ms\":%.6f",
		strcmp(side, "start") == 0 ? "started" : "finished",
		unix_seconds(boundary->wall), side, boundary->monotonic_ns,
		side, boundary->uncertainty_ms);
}

void
citracer_executor_timing_json(StringInfo output,
							 const CitracerExecutorTiming *timing,
							 bool terminal_complete)
{
	uint32 i;
	bool complete;

	if (timing == NULL || !timing->enabled)
	{
		appendStringInfoString(output, "null");
		return;
	}
	complete = terminal_complete && !timing->failed &&
		timing->call_count == timing->count;
	for (i = 0; i < timing->count; i++)
		complete = complete && timing->segments[i].ended;
	appendStringInfoString(output,
		"{\"schema_version\":1,\"source\":\"postgres_executor_segments\","
		"\"scope\":\"executor_run_and_finish\",\"clock\":\"clock_monotonic\",");
	append_clock_identity(output);
	appendStringInfo(output,
		"\"call_count\":" UINT64_FORMAT ",\"dropped_segment_count\":" UINT64_FORMAT ","
		"\"complete\":%s,\"segments\":[",
		timing->call_count, timing->dropped_segment_count, complete ? "true" : "false");
	for (i = 0; i < timing->count; i++)
	{
		const CitracerExecutorSegment *segment = &timing->segments[i];
		const char *status = !segment->ended ? "incomplete" :
			segment->aborted ? "aborted" :
			!segment->start.valid || !segment->end.valid ||
			segment->end.monotonic_ns < segment->start.monotonic_ns ?
			"clock_error" : "completed";

		if (i > 0)
			appendStringInfoChar(output, ',');
		appendStringInfo(output, "{\"call_index\":" UINT64_FORMAT
						 ",\"kind\":\"%s\",\"status\":\"%s\",",
						 segment->call_index, segment->is_finish ? "finish" : "run",
						 status);
		append_boundary(output, "start", &segment->start);
		appendStringInfoChar(output, ',');
		append_boundary(output, "end", &segment->end);
		appendStringInfoChar(output, '}');
	}
	appendStringInfoString(output, "]}");
}
