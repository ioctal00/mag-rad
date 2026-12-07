"""Offline tests of the actual C segment producer, with fake clocks and PG memory.

No PostgreSQL server, SQL, wall-clock sleeps, or infra are involved. Nested and
overlapping intervals are checked as serialized evidence only: the new segment
format does not yet have a validated union consumer.
"""

import json
import shutil
import subprocess
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extensions/citracer_pg"
PG_EPOCH_UNIX = 946684800

POSTGRES_HEADER = r"""
#ifndef TEST_POSTGRES_H
#define TEST_POSTGRES_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <inttypes.h>
#include <string.h>
typedef uint16_t uint16;
typedef uint32_t uint32;
typedef uint64_t uint64;
typedef int32_t int32;
typedef uint32 Oid;
typedef size_t Size;
typedef uintptr_t Datum;
typedef void *MemoryContext;
#define UINT64CONST(value) UINT64_C(value)
#define UINT64_FORMAT "%" PRIu64
#define Min(a, b) ((a) < (b) ? (a) : (b))
#define MemSet(pointer, value, size) memset(pointer, value, size)
#endif
"""

STRINGINFO_HEADER = r"""
#ifndef TEST_STRINGINFO_H
#define TEST_STRINGINFO_H
#include <stddef.h>
typedef struct StringInfoData {
    char *data;
    size_t len;
    size_t capacity;
} StringInfoData;
typedef StringInfoData *StringInfo;
void appendStringInfo(StringInfo output, const char *format, ...);
void appendStringInfoString(StringInfo output, const char *value);
void appendStringInfoChar(StringInfo output, char value);
#endif
"""

TIMESTAMP_HEADER = r"""
#ifndef TEST_TIMESTAMP_H
#define TEST_TIMESTAMP_H
#include <stdint.h>
typedef int64_t TimestampTz;
#define POSTGRES_EPOCH_JDATE 2451545
#define UNIX_EPOCH_JDATE 2440588
#define SECS_PER_DAY 86400
TimestampTz GetCurrentTimestamp(void);
#endif
"""

MEMORY_HEADER = r"""
#ifndef TEST_MEMORY_H
#define TEST_MEMORY_H
#include "postgres.h"
#define MCXT_ALLOC_NO_OOM 1
void *MemoryContextAllocExtended(MemoryContext context, Size size, int flags);
void pfree(void *pointer);
#endif
"""

HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
#include <unistd.h>
#include "citracer_pg.h"
#include "utils/memutils.h"

static uint64 before_ns, after_ns;
static TimestampTz wall_us;
static int failure, clock_step, failures_remaining;
static unsigned int clock_calls, wall_calls, allocation_calls, frees;
static size_t live_allocations, largest_allocation;
static MemoryContext last_context;
static char sample_order[64];
static size_t sample_order_length;

static void record_sample(char sample)
{
    if (sample_order_length + 1 < sizeof(sample_order))
        sample_order[sample_order_length++] = sample;
}

static int harness_clock_gettime(clockid_t clock_id, struct timespec *value)
{
    uint64 ns;
    assert(clock_id == CLOCK_MONOTONIC);
    assert(clock_step < 2);
    clock_calls++;
    record_sample('M');
    clock_step++;
    if (failure == clock_step) {
        errno = EIO;
        return -1;
    }
    ns = clock_step == 1 ? before_ns : after_ns;
    value->tv_sec = (time_t) (ns / UINT64CONST(1000000000));
    value->tv_nsec = (long) (ns % UINT64CONST(1000000000));
    return 0;
}

TimestampTz GetCurrentTimestamp(void)
{
    assert(clock_step == 1);
    wall_calls++;
    record_sample('W');
    return wall_us;
}

void *MemoryContextAllocExtended(MemoryContext context, Size size, int flags)
{
    void *result;
    assert(context != NULL);
    assert(flags == MCXT_ALLOC_NO_OOM);
    allocation_calls++;
    last_context = context;
    if (size > largest_allocation)
        largest_allocation = size;
    if (failures_remaining > 0) {
        failures_remaining--;
        return NULL;
    }
    result = malloc(size);
    assert(result != NULL);
    live_allocations++;
    return result;
}

void pfree(void *pointer)
{
    assert(pointer != NULL);
    assert(live_allocations > 0);
    live_allocations--;
    frees++;
    free(pointer);
}

void appendStringInfo(StringInfo output, const char *format, ...)
{
    va_list args, copy;
    int length;
    size_t needed;
    va_start(args, format);
    va_copy(copy, args);
    length = vsnprintf(NULL, 0, format, copy);
    va_end(copy);
    assert(length >= 0);
    needed = output->len + (size_t) length + 1;
    if (needed > output->capacity) {
        output->capacity = needed * 2;
        output->data = realloc(output->data, output->capacity);
        assert(output->data != NULL);
    }
    vsnprintf(output->data + output->len, (size_t) length + 1, format, args);
    va_end(args);
    output->len += (size_t) length;
}

void appendStringInfoString(StringInfo output, const char *value)
{
    appendStringInfo(output, "%s", value);
}

void appendStringInfoChar(StringInfo output, char value)
{
    appendStringInfo(output, "%c", value);
}


static int boot_mode, namespace_mode;
static unsigned int proc_open_calls, proc_read_calls, proc_close_calls, namespace_calls;

static FILE *harness_fopen(const char *path, const char *mode)
{
    assert(strcmp(path, "/proc/sys/kernel/random/boot_id") == 0);
    assert(strcmp(mode, "r") == 0);
    proc_open_calls++;
    return boot_mode == 1 ? NULL : stdin;
}

static char *harness_fgets(char *buffer, int size, FILE *file)
{
    const char *text;
    size_t length;
    assert(file == stdin);
    assert(size > 0);
    proc_read_calls++;
    if (boot_mode == 2)
        return NULL;
    switch (boot_mode) {
        case 3: text = "01234567-89ab-cdef-0123-456789abcde\""; break;
        case 4: text = "short\n"; break;
        case 5: text = "111111111111111111111111111111111111111111111111"; break;
        case 6: text = "fedcba98-7654-3210-fedc-ba9876543210\n"; break;
        default: text = "01234567-89ab-cdef-0123-456789abcdef\n"; break;
    }
    length = strlen(text);
    if (length >= (size_t) size)
        length = (size_t) size - 1;
    memcpy(buffer, text, length);
    buffer[length] = '\0';
    return buffer;
}

static int harness_fclose(FILE *file)
{
    assert(file == stdin);
    proc_close_calls++;
    return 0;
}

static ssize_t harness_readlink(const char *path, char *buffer, size_t size)
{
    const char *text;
    size_t length;
    assert(strcmp(path, "/proc/self/ns/time") == 0);
    namespace_calls++;
    if (namespace_mode == 1)
        return -1;
    if (namespace_mode == 2)
        return 0;
    if (namespace_mode == 3) {
        memset(buffer, '1', size);
        memcpy(buffer, "time:[", Min(size, 6));
        return (ssize_t) size;
    }
    switch (namespace_mode) {
        case 4: text = "time:[\"42\"]"; break;
        case 5: text = "net:[4026531834]"; break;
        case 6: text = "time:[77]"; break;
        default: text = "time:[4026531834]"; break;
    }
    length = Min(strlen(text), size);
    memcpy(buffer, text, length);
    return (ssize_t) length;
}

#define fopen harness_fopen
#define fgets harness_fgets
#define fclose harness_fclose
#define readlink harness_readlink
#define clock_gettime harness_clock_gettime
#include "executor_timing.c"
#undef clock_gettime
#undef fopen
#undef fgets
#undef fclose
#undef readlink

/* B arms one boundary; N/S/E/J initialize/start/end/serialize a query state.
 * State -1 supplies NULL. F injects allocation failures, never real OOM.
 * I selects proc-read fixtures; no test reads the host's actual clock identity.
 */
int main(void)
{
    CitracerExecutorTiming states[4] = {0};
    char line[256], operation;
    int id, value, index;
    while (fgets(line, sizeof(line), stdin) != NULL) {
        CitracerExecutorTiming *timing;
        if (sscanf(line, " %c", &operation) != 1)
            continue;
        if (operation == 'B') {
            assert(sscanf(line, "B %" SCNu64 " %" SCNu64 " %" SCNd64 " %d",
                          &before_ns, &after_ns, &wall_us, &failure) == 4);
            clock_step = 0;
            continue;
        }
        if (operation == 'F') {
            assert(sscanf(line, "F %d", &failures_remaining) == 1);
            continue;
        }
        if (operation == 'I') {
            assert(sscanf(line, "I %d %d", &boot_mode, &namespace_mode) == 2);
            continue;
        }
        assert(sscanf(line + 1, "%d", &id) == 1);
        assert(id >= -1 && id < 4);
        timing = id < 0 ? NULL : &states[id];
        switch (operation) {
            case 'N':
                assert(timing != NULL);
                assert(sscanf(line, "N %d %d", &id, &value) == 2);
                assert(timing->segments == NULL);
                timing->enabled = value != 0;
                timing->memory_context = timing;
                break;
            case 'S':
                assert(sscanf(line, "S %d %d", &id, &value) == 2);
                index = citracer_executor_segment_start(timing, value != 0);
                printf("{\"index\":%d}\n", index);
                break;
            case 'E':
                assert(sscanf(line, "E %d %d %d", &id, &index, &value) == 3);
                citracer_executor_segment_end(timing, index, value != 0);
                break;
            case 'J': {
                StringInfoData output = {0};
                assert(sscanf(line, "J %d %d", &id, &value) == 2);
                citracer_executor_timing_json(&output, timing, value != 0);
                printf("{\"timing\":%s,\"clock_calls\":%u,\"wall_calls\":%u,"
                       "\"sample_order\":\"%s\",\"allocation_calls\":%u,"
                       "\"frees\":%u,\"live_allocations\":%zu,"
                       "\"largest_allocation\":%zu,\"segment_size\":%zu,"
                       "\"limit\":%d,\"capacity\":%u,\"count\":%u,"
                       "\"call_count\":" UINT64_FORMAT ",\"failed\":%s,"
                       "\"correct_memory_context\":%s,\"proc_open_calls\":%u,"
                       "\"proc_read_calls\":%u,\"proc_close_calls\":%u,"
                       "\"namespace_calls\":%u}\n",
                       output.data, clock_calls, wall_calls, sample_order,
                       allocation_calls, frees, live_allocations,
                       largest_allocation, sizeof(CitracerExecutorSegment),
                       CITRACER_MAX_EXECUTOR_SEGMENTS,
                       timing ? timing->capacity : 0, timing ? timing->count : 0,
                       timing ? timing->call_count : 0,
                       timing && timing->failed ? "true" : "false",
                       timing && last_context == timing->memory_context ? "true" : "false",
                       proc_open_calls, proc_read_calls, proc_close_calls, namespace_calls);
                free(output.data);
                break;
            }
            default:
                return 2;
        }
    }
    for (id = 0; id < 4; id++)
        if (states[id].segments != NULL)
            pfree(states[id].segments);
    assert(live_allocations == 0);
    return 0;
}
"""


PARENT_HARNESS = r"""
#include <assert.h>
#include <setjmp.h>
#include <stdio.h>
#include <stdlib.h>
#include "postgres.h"

typedef struct QueryDesc { int action; } QueryDesc;
typedef struct CitracerQueryCaptureState {
    int captured_nesting_level;
    uint64 backend_statement_sequence;
    bool parent_sequence_valid;
    uint64 parent_backend_statement_sequence;
    const char *parent_link_status;
} CitracerQueryCaptureState;

static int nesting_level, executor_start_depth, executor_end_depth;
static uint64 backend_statement_sequence;
static CitracerQueryCaptureState *active_capture_state;
static jmp_buf *exception_stack;

/* Model PostgreSQL's catch/rethrow stack, not the production executor. */
#define PG_TRY() do { \
    jmp_buf local_exception; jmp_buf *saved_exception = exception_stack; \
    if (setjmp(local_exception) == 0) { exception_stack = &local_exception
#define PG_CATCH() } else { exception_stack = saved_exception
#define PG_END_TRY() } exception_stack = saved_exception; } while (0)
#define PG_RE_THROW() longjmp(*exception_stack, 1)

static void citracer_ExecutorStartInner(QueryDesc *query_desc, int eflags);
static void citracer_ExecutorEndInner(QueryDesc *query_desc);

@START_WRAPPER@
@END_WRAPPER@
@CAPTURE_PARENT@

static void record_status(void)
{
    CitracerQueryCaptureState record = {0};
    CitracerQueryCaptureState *state = &record, *parent;
    int captured_nesting_level = nesting_level;
@PARENT_STATUS@
    printf("{\"status\":\"%s\",\"legacy_depth\":%d,\"parent_valid\":%s,"
           "\"parent_sequence\":" UINT64_FORMAT ",\"sequence\":" UINT64_FORMAT ","
           "\"start_depth\":%d,\"end_depth\":%d}\n",
           state->parent_link_status, state->captured_nesting_level,
           state->parent_sequence_valid ? "true" : "false",
           state->parent_backend_statement_sequence, state->backend_statement_sequence,
           executor_start_depth, executor_end_depth);
}

static void citracer_ExecutorStartInner(QueryDesc *query_desc, int eflags)
{
    (void) eflags;
    if (query_desc->action == 1 || query_desc->action == 3) {
        QueryDesc nested = {query_desc->action == 3 ? 2 : 0};
        citracer_ExecutorStart(&nested, 0);
    }
    record_status();
    if (query_desc->action == 2)
        longjmp(*exception_stack, 1);
}

static void citracer_ExecutorEndInner(QueryDesc *query_desc)
{
    if (query_desc->action == 1 || query_desc->action == 3) {
        QueryDesc nested = {query_desc->action == 3 ? 2 : 0};
        citracer_ExecutorStart(&nested, 0);
    }
    if (query_desc->action == 2)
        longjmp(*exception_stack, 1);
}

int main(int argc, char **argv)
{
    CitracerQueryCaptureState parent = {0};
    QueryDesc query;
    jmp_buf outer;
    volatile int caught = 0;
    assert(argc == 4);
    query.action = atoi(argv[2]);
    nesting_level = atoi(argv[3]);
    if (nesting_level) {
        parent.backend_statement_sequence = 41;
        active_capture_state = &parent;
    }
    exception_stack = &outer;
    if (setjmp(outer) == 0) {
        if (argv[1][0] == 's')
            citracer_ExecutorStart(&query, 0);
        else
            citracer_ExecutorEnd(&query);
    } else {
        caught = 1;
    }
    assert(exception_stack == &outer);
    printf("{\"caught\":%s,\"start_depth\":%d,\"end_depth\":%d,\"legacy_depth\":%d}\n",
           caught ? "true" : "false", executor_start_depth, executor_end_depth, nesting_level);
    return 0;
}
"""


def parent_harness():
    source = (EXTENSION / "src/hooks.c").read_text(encoding="utf-8")
    program = PARENT_HARNESS
    for name, placeholder in (
        ("citracer_ExecutorStart", "@START_WRAPPER@"),
        ("citracer_ExecutorEnd", "@END_WRAPPER@"),
    ):
        marker = f"static void\n{name}("
        function = marker + source.split(marker, 1)[1].split("\nstatic void\n", 1)[0]
        program = program.replace(placeholder, function)
    marker = "static CitracerQueryCaptureState *\ncapture_parent_for_level("
    function = (
        marker + source.split(marker, 1)[1].split("\nstatic CitracerQueryCaptureState *\n", 1)[0]
    )
    program = program.replace("@CAPTURE_PARENT@", function)
    marker = "state->captured_nesting_level = captured_nesting_level;"
    block = marker + source.split(marker, 1)[1].split("\n\tstate->event_context =", 1)[0]
    return program.replace("@PARENT_STATUS@", block)


def boundary(before, after=None, wall=0, failure=0):
    return f"B {before} {before if after is None else after} {wall} {failure}"


def segment(start, end, *, state=0, index=0, finish=False, aborted=False):
    return [
        boundary(start, wall=start // 1000),
        f"S {state} {int(finish)}",
        boundary(end, wall=end // 1000),
        f"E {state} {index} {int(aborted)}",
    ]


@unittest.skipUnless(shutil.which("cc"), "C compiler unavailable")
class ExecutorSegmentsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary = TemporaryDirectory(prefix="citracer-executor-segments-")
        cls.addClassCleanup(cls.temporary.cleanup)
        directory = Path(cls.temporary.name)
        headers = {
            "postgres.h": POSTGRES_HEADER,
            "executor/executor.h": "typedef struct QueryDesc QueryDesc;\n",
            "lib/stringinfo.h": STRINGINFO_HEADER,
            "utils/timestamp.h": TIMESTAMP_HEADER,
            "utils/memutils.h": MEMORY_HEADER,
        }
        for name, content in headers.items():
            path = directory / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content, encoding="ascii")
        for name, program in (("segments", HARNESS), ("parents", parent_harness())):
            source = directory / f"{name}.c"
            source.write_text(program, encoding="ascii")
            binary = directory / name
            completed = subprocess.run(
                [
                    "cc",
                    "-std=c11",
                    "-D_POSIX_C_SOURCE=200809L",
                    "-O1",
                    "-Wall",
                    "-Wextra",
                    "-Werror",
                    "-I",
                    str(directory),
                    "-I",
                    str(EXTENSION / "include"),
                    "-I",
                    str(EXTENSION / "src"),
                    str(source),
                    "-o",
                    str(binary),
                ],
                text=True,
                capture_output=True,
                timeout=30,
            )
            if completed.returncode:
                raise AssertionError(f"C {name} harness compilation failed:\n{completed.stderr}")
        cls.binary = directory / "segments"
        cls.parent_binary = directory / "parents"

    def run_commands(self, *commands):
        result = subprocess.run(
            [str(self.binary)],
            input="\n".join(commands) + "\n",
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return [json.loads(line) for line in result.stdout.splitlines()]

    def timing(self, *commands, terminal=True):
        return self.run_commands("N 0 1", *commands, f"J 0 {int(terminal)}")[-1]

    def parent_case(self, hook, action, legacy_depth):
        result = subprocess.run(
            [str(self.parent_binary), hook, str(action), str(legacy_depth)],
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        records = [json.loads(line) for line in result.stdout.splitlines()]
        restored = records.pop()
        self.assertEqual(restored["start_depth"], 0)
        self.assertEqual(restored["end_depth"], 0)
        self.assertEqual(restored["legacy_depth"], legacy_depth)
        for index, record in enumerate(records, 1):
            self.assertEqual(record["legacy_depth"], legacy_depth)
            self.assertEqual(record["parent_valid"], bool(legacy_depth))
            self.assertEqual(record["parent_sequence"], 41 if legacy_depth else 0)
            self.assertEqual(record["sequence"], index)
        return records, restored

    def test_start_end_guards_fail_closed_without_rewriting_legacy_parent(self):
        for depth in (0, 1):
            with self.subTest(legacy_depth=depth):
                normal_status = "captured_parent" if depth else "explicit_root"
                records, restored = self.parent_case("start", 0, depth)
                self.assertEqual([r["status"] for r in records], [normal_status])
                self.assertFalse(restored["caught"])
                records, _ = self.parent_case("start", 1, depth)
                self.assertEqual([r["status"] for r in records], ["incomplete", normal_status])
                self.assertEqual([r["start_depth"] for r in records], [2, 1])
                records, _ = self.parent_case("end", 1, depth)
                self.assertEqual([r["status"] for r in records], ["incomplete"])
                self.assertEqual(records[0]["end_depth"], 1)
                self.assertEqual(records[0]["start_depth"], 1)

    def test_start_end_guards_restore_depth_on_direct_and_nested_errors(self):
        for hook in ("start", "end"):
            for action in (2, 3):
                for depth in (0, 1):
                    with self.subTest(hook=hook, nested=action == 3, legacy_depth=depth):
                        records, restored = self.parent_case(hook, action, depth)
                        self.assertTrue(restored["caught"])
                        if action == 3:
                            self.assertEqual([r["status"] for r in records], ["incomplete"])

    def test_clock_identity_is_read_once_and_cached_across_query_states(self):
        records = self.run_commands(
            "N 0 1",
            "N 1 1",
            "I 0 0",
            "J 0 0",
            "I 6 6",
            "J 1 0",
            "J 0 1",
        )
        for record in records:
            self.assertEqual(
                record["timing"]["clock_boot_id"], "01234567-89ab-cdef-0123-456789abcdef"
            )
            self.assertEqual(record["timing"]["clock_namespace"], "time:[4026531834]")
            for key in (
                "proc_open_calls",
                "proc_read_calls",
                "proc_close_calls",
                "namespace_calls",
            ):
                self.assertEqual(record[key], 1, key)

    def test_clock_identity_unavailable_is_null_and_failure_is_cached(self):
        for boot_mode, namespace_mode in ((1, 1), (2, 2)):
            with self.subTest(boot_mode=boot_mode, namespace_mode=namespace_mode):
                records = self.run_commands(
                    "N 0 1",
                    f"I {boot_mode} {namespace_mode}",
                    "J 0 0",
                    "I 0 0",
                    "J 0 1",
                )
                for record in records:
                    self.assertIsNone(record["timing"]["clock_boot_id"])
                    self.assertIsNone(record["timing"]["clock_namespace"])
                    self.assertEqual(record["proc_open_calls"], 1)
                    self.assertEqual(record["namespace_calls"], 1)
                    self.assertEqual(record["proc_read_calls"], int(boot_mode != 1))
                    self.assertEqual(record["proc_close_calls"], int(boot_mode != 1))

    def test_invalid_or_truncated_clock_identity_never_enters_json(self):
        for boot_mode in (0, 3, 4, 5):
            for namespace_mode in (0, 3, 4, 5):
                with self.subTest(boot_mode=boot_mode, namespace_mode=namespace_mode):
                    timing = self.timing(f"I {boot_mode} {namespace_mode}")["timing"]
                    self.assertEqual(
                        timing["clock_boot_id"],
                        "01234567-89ab-cdef-0123-456789abcdef" if boot_mode == 0 else None,
                    )
                    self.assertEqual(
                        timing["clock_namespace"],
                        "time:[4026531834]" if namespace_mode == 0 else None,
                    )

    def test_missing_clock_identity_does_not_erase_valid_local_segments(self):
        timing = self.timing("I 1 1", *segment(10, 30))["timing"]
        self.assertTrue(timing["complete"])
        self.assertIsNone(timing["clock_boot_id"])
        self.assertIsNone(timing["clock_namespace"])
        self.assertEqual(timing["segments"][0]["status"], "completed")
        self.assertEqual(timing["segments"][0]["start_monotonic_ns"], 10)
        self.assertEqual(timing["segments"][0]["end_monotonic_ns"], 30)

    def test_boundary_samples_wall_between_monotonic_reads(self):
        result = self.timing(
            boundary(999999900, 1000000300, wall=1234567),
            "S 0 0",
            boundary(2000000000, 2000006000, wall=2345678),
            "E 0 0 0",
        )
        timing = result["timing"]
        self.assertTrue(timing["complete"])
        self.assertEqual(timing["source"], "postgres_executor_segments")
        self.assertEqual(timing["schema_version"], 1)
        self.assertEqual(timing["scope"], "executor_run_and_finish")
        self.assertEqual(timing["clock"], "clock_monotonic")
        self.assertEqual(result["sample_order"], "MWMMWM")
        self.assertEqual((result["clock_calls"], result["wall_calls"]), (4, 2))
        record = timing["segments"][0]
        self.assertEqual(record["start_monotonic_ns"], 1000000100)
        self.assertEqual(record["end_monotonic_ns"], 2000003000)
        self.assertAlmostEqual(record["started_at_unix"], PG_EPOCH_UNIX + 1.234567)
        self.assertAlmostEqual(record["finished_at_unix"], PG_EPOCH_UNIX + 2.345678)
        self.assertAlmostEqual(record["start_boundary_uncertainty_ms"], 0.0012)
        self.assertAlmostEqual(record["end_boundary_uncertainty_ms"], 0.004)
        self.assertTrue(result["correct_memory_context"])

    def test_integer_nanoseconds_above_double_precision_are_not_rounded(self):
        start = 2**54 + 1
        result = self.timing(*segment(start, start + 17))["timing"]["segments"][0]
        self.assertEqual(result["start_monotonic_ns"], start)
        self.assertEqual(result["end_monotonic_ns"], start + 17)

    def test_zero_length_boundary_keeps_quantization_uncertainty(self):
        record = self.timing(*segment(0, 0))["timing"]["segments"][0]
        self.assertEqual(record["status"], "completed")
        self.assertEqual(record["start_boundary_uncertainty_ms"], 0.001)
        self.assertEqual(record["end_boundary_uncertainty_ms"], 0.001)

    def test_cursor_pause_remains_a_gap_between_distinct_calls(self):
        timing = self.timing(
            *segment(1000000, 3000000),
            *segment(103000000, 108000000, index=1),
            *segment(120000000, 121000000, index=2, finish=True),
        )["timing"]
        self.assertTrue(timing["complete"])
        self.assertEqual(timing["call_count"], 3)
        self.assertEqual(
            [
                (s["call_index"], s["kind"], s["start_monotonic_ns"], s["end_monotonic_ns"])
                for s in timing["segments"]
            ],
            [
                (1, "run", 1000000, 3000000),
                (2, "run", 103000000, 108000000),
                (3, "finish", 120000000, 121000000),
            ],
        )
        self.assertNotIn("duration_ms", timing)
        self.assertNotIn("activity_union_ms", timing)

    def test_nested_and_overlapping_query_states_keep_separate_intervals(self):
        results = self.run_commands(
            "N 0 1",
            "N 1 1",
            "N 2 1",
            boundary(0),
            "S 0 0",
            *segment(20, 40, state=1),
            boundary(50),
            "S 2 0",
            boundary(100),
            "E 0 0 0",
            boundary(150),
            "E 2 0 0",
            "J 0 1",
            "J 1 1",
            "J 2 1",
        )[-3:]
        for result, expected in zip(results, [(0, 100), (20, 40), (50, 150)], strict=True):
            with self.subTest(interval=expected):
                timing = result["timing"]
                self.assertTrue(timing["complete"])
                self.assertEqual(timing["call_count"], 1)
                record = timing["segments"][0]
                self.assertEqual(
                    (record["start_monotonic_ns"], record["end_monotonic_ns"]), expected
                )
                self.assertNotIn("activity_union_ms", timing)

    def test_null_and_disabled_do_not_sample_or_allocate(self):
        for state in (-1, 0):
            with self.subTest(state=state):
                results = self.run_commands(
                    "N 0 0",
                    f"S {state} 0",
                    f"E {state} -1 0",
                    f"J {state} 1",
                )
                self.assertEqual(results[0]["index"], -1)
                self.assertIsNone(results[1]["timing"])
                for field in (
                    "clock_calls",
                    "wall_calls",
                    "allocation_calls",
                    "call_count",
                    "proc_open_calls",
                    "proc_read_calls",
                    "namespace_calls",
                ):
                    self.assertEqual(results[1][field], 0, field)

    def test_empty_started_lifecycle_is_not_terminal_complete(self):
        timing = self.timing(terminal=False)["timing"]
        self.assertFalse(timing["complete"])
        self.assertEqual(timing["segments"], [])
        self.assertEqual(timing["call_count"], 0)

    def test_nonterminal_serialization_does_not_claim_completeness(self):
        timing = self.timing(*segment(0, 5), terminal=False)["timing"]
        self.assertFalse(timing["complete"])
        self.assertEqual(timing["segments"][0]["status"], "completed")

    def test_serialization_does_not_sample_boundaries_or_mutate_completion(self):
        results = self.run_commands(
            "N 0 1",
            boundary(0),
            "S 0 0",
            "J 0 0",
            boundary(10),
            "E 0 0 0",
            "J 0 0",
            "J 0 1",
        )
        partial, nonterminal, terminal = [r for r in results if "timing" in r]
        self.assertFalse(partial["timing"]["complete"])
        self.assertEqual(partial["timing"]["segments"][0]["status"], "incomplete")
        self.assertEqual(partial["clock_calls"], 2)
        self.assertFalse(nonterminal["timing"]["complete"])
        self.assertTrue(terminal["timing"]["complete"])
        self.assertEqual(nonterminal["timing"]["segments"], terminal["timing"]["segments"])
        self.assertEqual(terminal["clock_calls"], 4)
        self.assertEqual(terminal["wall_calls"], 2)

    def test_missing_end_is_preserved_with_null_endpoints(self):
        timing = self.timing(boundary(100), "S 0 0")["timing"]
        self.assertFalse(timing["complete"])
        record = timing["segments"][0]
        self.assertEqual(record["status"], "incomplete")
        self.assertEqual(record["start_monotonic_ns"], 100)
        for key in ("finished_at_unix", "end_monotonic_ns", "end_boundary_uncertainty_ms"):
            self.assertIsNone(record[key], key)

    def test_aborted_run_and_finish_keep_boundaries_but_fail_completeness(self):
        for finish in (False, True):
            with self.subTest(finish=finish):
                timing = self.timing(*segment(10, 30, finish=finish, aborted=True))["timing"]
                self.assertFalse(timing["complete"])
                record = timing["segments"][0]
                self.assertEqual(record["status"], "aborted")
                self.assertEqual(record["kind"], "finish" if finish else "run")
                self.assertEqual(
                    (record["start_monotonic_ns"], record["end_monotonic_ns"]), (10, 30)
                )

    def test_bad_indices_do_not_touch_the_record_or_clock(self):
        result = self.timing(
            *segment(10, 30),
            "E 0 -1 0",
            "E 0 1 0",
            "E 0 2147483647 0",
        )
        self.assertTrue(result["timing"]["complete"])
        self.assertEqual(result["clock_calls"], 4)

    def test_duplicate_end_keeps_first_boundary_and_marks_incomplete(self):
        result = self.timing(*segment(10, 30), "E 0 0 0")
        self.assertFalse(result["timing"]["complete"])
        self.assertEqual(result["timing"]["segments"][0]["end_monotonic_ns"], 30)
        self.assertEqual(result["clock_calls"], 4)

    def test_growth_preserves_prior_records_and_releases_old_allocation(self):
        commands = []
        for index in range(17):
            commands.extend(segment(index * 10, index * 10 + 5, index=index))
        result = self.timing(*commands)
        self.assertEqual(result["capacity"], 32)
        self.assertEqual(result["allocation_calls"], 2)
        self.assertEqual(result["frees"], 1)
        self.assertEqual(result["live_allocations"], 1)
        self.assertTrue(result["timing"]["complete"])
        self.assertEqual(
            [s["start_monotonic_ns"] for s in result["timing"]["segments"]], list(range(0, 170, 10))
        )

    def test_capacity_limit_drops_calls_without_sampling_or_unbounded_allocation(self):
        limit = self.timing()["limit"]
        self.assertEqual(limit, 65536)
        commands = []
        for index in range(limit):
            commands.extend(segment(index * 10, index * 10 + 5, index=index))
        results = self.run_commands("N 0 1", *commands, "S 0 0", "S 0 1", "J 0 1")
        result = results[-1]
        self.assertEqual([r["index"] for r in results[-3:-1]], [-1, -1])
        self.assertEqual(result["capacity"], limit)
        self.assertEqual(result["clock_calls"], limit * 4)
        self.assertEqual(result["largest_allocation"], limit * result["segment_size"])
        timing = result["timing"]
        self.assertFalse(timing["complete"])
        self.assertEqual(timing["call_count"], limit + 2)
        self.assertEqual(timing["dropped_segment_count"], 2)
        self.assertEqual(len(timing["segments"]), limit)
        self.assertEqual(timing["segments"][-1]["call_index"], limit)

    def test_initial_allocation_failure_can_recover_without_hiding_dropped_call(self):
        results = self.run_commands(
            "N 0 1",
            "F 1",
            "S 0 0",
            "J 0 1",
            *segment(10, 30),
            "J 0 1",
        )
        self.assertEqual(results[0]["index"], -1)
        self.assertEqual(results[1]["clock_calls"], 0)
        timing = results[-1]["timing"]
        self.assertFalse(timing["complete"])
        self.assertEqual(timing["dropped_segment_count"], 1)
        self.assertEqual(timing["call_count"], 2)
        self.assertEqual(timing["segments"][0]["call_index"], 2)

    def test_failed_growth_preserves_all_previous_records(self):
        commands = []
        for index in range(16):
            commands.extend(segment(index * 10, index * 10 + 5, index=index))
        result = self.timing(*commands, "F 2", "S 0 0", "S 0 1")
        self.assertEqual(result["capacity"], 16)
        self.assertEqual(result["frees"], 0)
        self.assertEqual(result["live_allocations"], 1)
        self.assertEqual(result["clock_calls"], 64)
        self.assertFalse(result["timing"]["complete"])
        self.assertEqual(result["timing"]["dropped_segment_count"], 2)
        self.assertEqual(
            [s["call_index"] for s in result["timing"]["segments"]], list(range(1, 17))
        )

    def test_clock_failure_or_reversed_bracket_nulls_only_affected_boundary(self):
        for side in ("start", "end"):
            for failure in ("before", "after", "reversed_bracket"):
                with self.subTest(side=side, failure=failure):
                    bad = (
                        boundary(200, 100, wall=99)
                        if failure == "reversed_bracket"
                        else boundary(
                            100,
                            200,
                            wall=99,
                            failure=1 if failure == "before" else 2,
                        )
                    )
                    result = self.timing(
                        bad if side == "start" else boundary(0),
                        "S 0 0",
                        bad if side == "end" else boundary(1000),
                        "E 0 0 0",
                    )
                    timing = result["timing"]
                    self.assertFalse(timing["complete"])
                    record = timing["segments"][0]
                    self.assertEqual(record["status"], "clock_error")
                    wall_key = "started_at_unix" if side == "start" else "finished_at_unix"
                    for key in (
                        wall_key,
                        f"{side}_monotonic_ns",
                        f"{side}_boundary_uncertainty_ms",
                    ):
                        self.assertIsNone(record[key], key)
                    good_side = "end" if side == "start" else "start"
                    self.assertIsNotNone(record[f"{good_side}_monotonic_ns"])
                    self.assertEqual(result["clock_calls"], 3 if failure == "before" else 4)

    def test_aborted_clock_failure_remains_aborted_with_unknown_end(self):
        timing = self.timing(
            boundary(0),
            "S 0 0",
            boundary(10, failure=1),
            "E 0 0 1",
        )["timing"]
        self.assertFalse(timing["complete"])
        self.assertEqual(timing["segments"][0]["status"], "aborted")
        self.assertIsNone(timing["segments"][0]["end_monotonic_ns"])

    def test_cross_boundary_monotonic_reversal_is_not_reported_as_completed(self):
        timing = self.timing(*segment(100, 50))["timing"]
        self.assertFalse(timing["complete"])
        self.assertEqual(timing["segments"][0]["status"], "clock_error")


if __name__ == "__main__":
    unittest.main()
