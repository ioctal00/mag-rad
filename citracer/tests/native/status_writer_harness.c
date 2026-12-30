/* Fault-injection shim for the actual write_status_file function, not a PG ABI test. */
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <inttypes.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>

typedef uint32_t uint32;
typedef uint64_t uint64;
typedef int64_t TimestampTz;
#define MAXPGPATH 1024
#define PG_BINARY 0
#define UINT64_FORMAT "%" PRIu64
typedef struct { char *data; int len; } StringInfoData;
static int live_buffers, open_files, mode, open_calls;
static uint64 calls;
static char *citracer_spool_directory = "/unused";
static void initStringInfo(StringInfoData *s) {
    s->data = malloc(8192); assert(s->data); s->len = 0; live_buffers++;
}
static void appendStringInfo(StringInfoData *s, const char *fmt, ...) {
    va_list ap; va_start(ap, fmt);
    int n = vsnprintf(s->data+s->len, 8192-s->len, fmt, ap);
    va_end(ap); assert(n >= 0 && n < 8192-s->len); s->len += n;
}
static void appendStringInfoString(StringInfoData *s, const char *v) {
    appendStringInfo(s, "%s", v);
}
static void pfree(void *p) { free(p); live_buffers--; }
static TimestampTz GetCurrentTimestamp(void) { return 42; }
static double timestamp_to_unix_seconds(TimestampTz t) { return (double)t; }
static int OpenTransientFilePerm(const char *p, int flags, int perms) {
    (void)p; (void)flags; (void)perms; open_calls++;
    if (mode == 1 || mode == 7) { errno = mode == 7 && open_calls == 1 ? EEXIST : EACCES; return -1; }
    if (mode == 6 && open_calls == 1) { errno = EEXIST; return -1; }
    open_files++; return 3;
}
static int CloseTransientFile(int fd) { (void)fd; open_files--; return mode == 4 ? -1 : 0; }
static int fake_chmod(int fd, int perms) { (void)fd; (void)perms; return mode == 2 ? -1 : 0; }
static int fake_unlink(const char *p) { (void)p; return 0; }
static int fake_rename(const char *a, const char *b) { (void)a; (void)b; return mode == 5 ? -1 : 0; }
static bool write_all(int fd, const char *p, size_t n) {
    (void)fd; assert(n && p[0] == '{'); return mode != 3;
}
#define fchmod fake_chmod
#define unlink fake_unlink
#define rename fake_rename

/* Actual queue stats declaration and writer function are inserted by the test. */
@QUEUE_STATS@
static void citracer_queue_stats(CitracerQueueStats *s) {
    memset(s, 0, sizeof(*s)); s->last_flush_at = calls % 2;
}
@WRITE_STATUS@

int main(void) {
    for (mode = 0; mode < 8; mode++) {
        for (int i = 0; i < 100000; i++) {
            open_calls = 0;
            write_status_file(); calls++;
            if (live_buffers || open_files) {
                fprintf(stderr, "mode=%d call=%" PRIu64 " live_buffers=%d open_files=%d\n",
                        mode, calls, live_buffers, open_files);
                return 1;
            }
        }
    }
    puts("800000 status writes; 8 I/O modes; no retained buffers or open files");
    return 0;
}
