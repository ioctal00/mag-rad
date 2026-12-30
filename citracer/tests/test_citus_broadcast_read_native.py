"""Compile the actual citus_fetch.c with PostgreSQL shims and run its broadcast checks."""

from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extensions/citracer_pg"

POSTGRES_SHIM = """
#ifndef CITRACER_TEST_POSTGRES_H
#define CITRACER_TEST_POSTGRES_H
#include <ctype.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
typedef uint8_t uint8;
typedef uint16_t uint16;
typedef uint32_t uint32;
typedef uint64_t uint64;
typedef int16_t int16;
typedef int32_t int32;
typedef int64_t int64;
typedef size_t Size;
typedef unsigned int Oid;
typedef uintptr_t Datum;
typedef int64 TimestampTz;
typedef int16 AttrNumber;
typedef struct MemoryContextData *MemoryContext;
typedef struct StringInfoData { char *data; int len; } StringInfoData;
typedef StringInfoData *StringInfo;
typedef struct QueryDesc { const char *sourceText; } QueryDesc;
typedef enum XactEvent { XACT_EVENT_COMMIT = 0 } XactEvent;
typedef void (*XactCallback) (XactEvent event, void *arg);
#define PG_UINT32_MAX UINT32_MAX
#define UINT64_FORMAT "%" PRIu64
#define MAXPGPATH 1024
#define MemSet(pointer, value, length) memset((pointer), (value), (length))
extern char *DataDir;
extern long live_allocations;
Oid GetUserId(void);
void *palloc0(Size size);
char *pnstrdup(const char *value, Size length);
void pfree(void *pointer);
MemoryContext MemoryContextSwitchTo(MemoryContext context);
int pg_strncasecmp(const char *left, const char *right, size_t length);
void RegisterXactCallback(XactCallback callback, void *argument);
void UnregisterXactCallback(XactCallback callback, void *argument);
#endif
"""

EMPTY_HEADERS = (
    "access/xact.h",
    "miscadmin.h",
    "executor/executor.h",
    "lib/stringinfo.h",
    "utils/timestamp.h",
)


class CitusBroadcastReadNativeTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "C compiler unavailable")
    def test_actual_citus_fetch_source_measures_broadcast_files(self):
        with TemporaryDirectory() as tmp:
            include = Path(tmp) / "include"
            include.mkdir()
            (include / "postgres.h").write_text(POSTGRES_SHIM)
            for name in EMPTY_HEADERS:
                path = include / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("")
            binary = Path(tmp) / "harness"
            build = subprocess.run(
                [
                    "cc", "-std=c11", "-D_GNU_SOURCE", "-O1", "-Wall", "-Wextra",
                    "-Werror", "-Wno-unused-parameter", "-Wno-unused-function",
                    "-I", str(include), "-I", str(EXTENSION / "include"),
                    str(EXTENSION / "src/citus_fetch.c"),
                    str(ROOT / "tests/native/citus_broadcast_read_harness.c"),
                    "-o", str(binary),
                ],
                capture_output=True,
                text=True,
            )
            self.assertEqual(build.returncode, 0, build.stderr)
            result = subprocess.run(
                [str(binary)], capture_output=True, text=True, timeout=30
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("broadcast read harness passed", result.stdout)

    def test_hooks_route_broadcast_reads_without_row_receiver(self):
        hooks = (EXTENSION / "src/hooks.c").read_text()
        event = (EXTENSION / "src/event.c").read_text()
        self.assertIn("citracer_citus_is_broadcast_read_query(query_text)", hooks)
        self.assertIn(
            "state->result_capture.kind == CITRACER_RESULT_BROADCAST_READ ||", hooks
        )
        self.assertIn("citracer_citus_broadcast_read_complete(", hooks)
        self.assertIn('"citus_broadcast_read"', event)
        self.assertIn('"citus_broadcast_result_file_bytes_at_reader"', event)


if __name__ == "__main__":
    unittest.main()
