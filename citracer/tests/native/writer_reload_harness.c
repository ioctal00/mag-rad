#include <assert.h>
#include <setjmp.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdlib.h>

typedef size_t Size;
typedef uintptr_t Datum;
typedef uint64_t uint64;
typedef struct { int depth; } CitracerQueueStats;
#define SIGTERM 1
#define SIGHUP 2
#define PGC_SIGHUP 3
#define WL_LATCH_SET 1
#define WL_TIMEOUT 2
#define WL_EXIT_ON_PM_DEATH 4
#define WL_POSTMASTER_DEATH 8
#define PG_WAIT_EXTENSION 0
#define Max(a,b) ((a) > (b) ? (a) : (b))
#define CHECK_FOR_INTERRUPTS() ((void)0)
#define pqsignal(a,b) ((void)0)
#define BackgroundWorkerUnblockSignals() ((void)0)
#define before_shmem_exit(a,b) ((void)0)
#define citracer_queue_register_writer(a,b) ((void)0)
#define ResetLatch(a) ((void)0)
static bool got_sigterm, got_sighup;
static int citracer_queue_event_bytes = 1024, citracer_max_plan_bytes = 1024;
static int citracer_flush_interval_ms = 100, citracer_flush_coalesce_ms;
static int MyLatch, waits, reloads, flushes;
static Size allocated;
static void *allocation;
static jmp_buf done;
static void *palloc(Size n) { allocated = n; return allocation = malloc(n); }
static void *repalloc(void *p, Size n) { allocated = n; return allocation = realloc(p, n); }
static void ProcessConfigFile(int context) {
    assert(context == PGC_SIGHUP);
    citracer_max_plan_bytes = ++reloads == 1 ? 4096 : 512;
}
static uint64 flush_one_batch(char *buffer, Size capacity) {
    assert(buffer == allocation);
    assert(capacity <= allocated);
    assert(capacity >= (Size)Max(citracer_queue_event_bytes, citracer_max_plan_bytes));
    buffer[capacity - 1] = 1;
    flushes++;
    return 0;
}
static void write_status_file(void) {}
static void citracer_queue_stats(CitracerQueueStats *s) { s->depth = 0; }
static int WaitLatch(int a, int b, int c, int d) {
    (void)a; (void)b; (void)c; (void)d;
    if (++waits < 3) got_sighup = true;
    else got_sigterm = true;
    return WL_TIMEOUT;
}
static void proc_exit(int status) { assert(status == 0); longjmp(done, 1); }

/* ACTUAL_WRITER_MAIN */

int main(void) {
    if (setjmp(done) == 0) citracer_background_worker_main(0);
    assert(reloads == 2 && flushes == 4 && allocated == 4096);
    free(allocation);
    return 0;
}
