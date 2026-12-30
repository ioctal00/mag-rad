#include "postgres.h"

#include <stdio.h>
#include <string.h>
#include <time.h>
#if defined(__x86_64__) && defined(__linux__)
#include <cpuid.h>
#endif

#include "executor/executor.h"
#include "executor/instrument.h"
#include "miscadmin.h"
#include "nodes/execnodes.h"
#include "nodes/nodeFuncs.h"
#include "nodes/pg_list.h"
#include "utils/memutils.h"

#include "citracer_pg.h"

#define CITRACER_FAST_INSTR_MAGIC 0x4346494EU
#define CITRACER_FAST_STACK_MAX 1024

typedef struct CitracerFastInstrument
{
	Instrumentation instr;	/* MUST be first: PG & EXPLAIN read ps->instrument directly */
	uint32 magic;
	uint64 cycle_ticks;
	uint64 tsc_mult;
} CitracerFastInstrument;

typedef struct CitracerFastFrame
{
	uint64 self_ticks;
	uint64 child_ticks;
	bool has_buf_delta;
	BufferUsage buf_delta;
} CitracerFastFrame;

static CitracerFastFrame fast_stack[CITRACER_FAST_STACK_MAX];
static int fast_stack_depth = 0;
static uint64 stack_last_tick = 0;
static uint64 stack_tsc_mult = 0;
static bool stack_timer_active = false;
static bool stack_buf_valid = false;
static uint64 stack_bufsum = 0;
static BufferUsage stack_bufusage;

static uint64 cached_tsc_mult_q32 = 0;
static bool cached_tsc_ready = false;

static TupleTableSlot *citracer_exec_proc_node_root_first(PlanState *node);
static TupleTableSlot *citracer_exec_proc_node_root(PlanState *node);
static TupleTableSlot *citracer_exec_proc_node_child_first(PlanState *node);
static TupleTableSlot *citracer_exec_proc_node_child(PlanState *node);
static bool fast_instr_walker(PlanState *plan_state, void *context);

#if defined(__x86_64__) && defined(__linux__)
static inline uint64
read_rdtsc_raw(void)
{
	uint32 lo, hi;

	__asm__ __volatile__("rdtsc" : "=a"(lo), "=d"(hi) :: "memory");
	return ((uint64) hi << 32) | lo;
}

static bool
cpuinfo_has_flag(const char *flag)
{
	FILE *fp = fopen("/proc/cpuinfo", "r");
	char line[2048];
	size_t flag_len = strlen(flag);
	bool found = false;

	if (fp == NULL)
		return false;
	while (fgets(line, sizeof(line), fp) != NULL)
	{
		char *p;

		if (strncmp(line, "flags", 5) != 0)
			continue;
		p = strchr(line, ':');
		if (p == NULL)
			continue;
		while ((p = strstr(p, flag)) != NULL)
		{
			char prev = (p > line) ? p[-1] : ' ';
			char next = p[flag_len];

			if ((prev == ' ' || prev == '\t' || prev == ':') &&
				(next == ' ' || next == '\t' || next == '\n' || next == '\0'))
			{
				found = true;
				break;
			}
			p += flag_len;
		}
		break;
	}
	fclose(fp);
	return found;
}

static bool
clocksource_is_tsc_backed(void)
{
	FILE *fp = fopen("/sys/devices/system/clocksource/clocksource0/current_clocksource", "r");
	char buf[128];
	bool ok = false;

	if (fp == NULL)
		return false;
	if (fgets(buf, sizeof(buf), fp) != NULL)
	{
		buf[strcspn(buf, "\r\n")] = '\0';
		if (strcmp(buf, "tsc") == 0 ||
			strcmp(buf, "kvm-clock") == 0 ||
			strncmp(buf, "hyperv_clocksource", 18) == 0)
			ok = true;
	}
	fclose(fp);
	return ok;
}

static bool
cpu_has_constant_tsc(void)
{
	unsigned int eax = 0, ebx = 0, ecx = 0, edx = 0;

	if (__get_cpuid_max(0x80000000U, NULL) >= 0x80000007U)
	{
		__get_cpuid(0x80000007U, &eax, &ebx, &ecx, &edx);
		if ((edx & (1U << 8)) != 0)
			return true;
	}
	/* On KVM/cloud VMs, constant_tsc + tsc/kvm-clock provides constant-rate TSC. */
	return cpuinfo_has_flag("constant_tsc") && clocksource_is_tsc_backed();
}
#endif

static inline uint64
read_monotonic_ns(void)
{
	struct timespec ts;

	clock_gettime(CLOCK_MONOTONIC, &ts);
	return (uint64) ts.tv_sec * UINT64CONST(1000000000) + (uint64) ts.tv_nsec;
}

#if defined(__x86_64__) && defined(__linux__)
static bool
measure_tsc_mult_window(uint64 *mult_out)
{
	uint64 mono_s1, mono_s2, mono_e1, mono_e2;
	uint64 tsc_start, tsc_end;
	uint64 dt_ns, dt_tsc;
	struct timespec req;
	__uint128_t mult;

	mono_s1 = read_monotonic_ns();
	tsc_start = read_rdtsc_raw();
	mono_s2 = read_monotonic_ns();
	if (mono_s2 < mono_s1 || (mono_s2 - mono_s1) > 100000)
		return false;

	req.tv_sec = 0;
	req.tv_nsec = 20000000L;	/* 20 ms */
	nanosleep(&req, NULL);

	mono_e1 = read_monotonic_ns();
	tsc_end = read_rdtsc_raw();
	mono_e2 = read_monotonic_ns();
	if (mono_e2 < mono_e1 || (mono_e2 - mono_e1) > 100000)
		return false;
	if (tsc_end <= tsc_start)
		return false;

	dt_ns = ((mono_e1 + mono_e2) / 2) - ((mono_s1 + mono_s2) / 2);
	dt_tsc = tsc_end - tsc_start;
	if (dt_ns < 15000000ULL || dt_tsc == 0)
		return false;

	mult = (((__uint128_t) dt_ns) << 32) / dt_tsc;
	/* Sanity check: 0.4 GHz .. 10 GHz => mult in [0.1 * 2^32, 2.5 * 2^32] */
	if (mult < (UINT64CONST(1) << 28) || mult > (UINT64CONST(1) << 34))
		return false;
	*mult_out = (uint64) mult;
	return true;
}
#endif

/*
 * Calibrate RDTSC frequency against CLOCK_MONOTONIC once at postmaster startup
 * inside the background worker, requiring two consecutive windows to agree
 * within 0.5% before publishing Q32 ns-per-tick multiplier to shmem.
 */
void
citracer_fast_instr_calibrate(void)
{
#if defined(__x86_64__) && defined(__linux__)
	int attempt;

	if (!cpu_has_constant_tsc())
	{
		citracer_queue_set_tsc_mult_q32(0);
		return;
	}

	for (attempt = 0; attempt < 3; attempt++)
	{
		uint64 m1 = 0, m2 = 0, diff;

		if (!measure_tsc_mult_window(&m1))
			continue;
		if (!measure_tsc_mult_window(&m2))
			continue;
		diff = m1 > m2 ? (m1 - m2) : (m2 - m1);
		if (diff * 200 <= m1)
		{
			citracer_queue_set_tsc_mult_q32(m1 / 2 + m2 / 2);
			return;
		}
	}
	citracer_queue_set_tsc_mult_q32(0);
#else
	citracer_queue_set_tsc_mult_q32(0);
#endif
}

static inline uint64
get_tsc_mult(void)
{
	if (unlikely(!cached_tsc_ready))
	{
		uint64 mult = citracer_queue_get_tsc_mult_q32();

		if (mult != 0)
		{
			cached_tsc_mult_q32 = mult;
			cached_tsc_ready = true;
		}
	}
	return cached_tsc_mult_q32;
}

static inline uint64
fast_read_ticks(uint64 tsc_mult)
{
#if defined(__x86_64__) && defined(__linux__)
	if (likely(tsc_mult != 0))
		return read_rdtsc_raw();
#endif
	(void) tsc_mult;
	return read_monotonic_ns();
}

static inline int64
fast_ticks_to_ns(uint64 ticks, uint64 tsc_mult)
{
#if defined(__x86_64__) && defined(__linux__)
	if (likely(tsc_mult != 0))
		return (int64) (((__uint128_t) ticks * tsc_mult) >> 32);
#endif
	(void) tsc_mult;
	return (int64) ticks;
}

/*
 * Sum all 10 monotonic block counters in pgBufferUsage.  I/O timing fields
 * only advance when a corresponding read/write block counter advances, so this
 * 10-field sum detects every pgBufferUsage change in half the loads.
 */
static inline uint64
bufusage_fingerprint(const BufferUsage *b)
{
	return (uint64) b->shared_blks_hit +
		(uint64) b->shared_blks_read +
		(uint64) b->shared_blks_dirtied +
		(uint64) b->shared_blks_written +
		(uint64) b->local_blks_hit +
		(uint64) b->local_blks_read +
		(uint64) b->local_blks_dirtied +
		(uint64) b->local_blks_written +
		(uint64) b->temp_blks_read +
		(uint64) b->temp_blks_written;
}

static inline void
bufusage_add(BufferUsage *dst, const BufferUsage *src)
{
	dst->shared_blks_hit += src->shared_blks_hit;
	dst->shared_blks_read += src->shared_blks_read;
	dst->shared_blks_dirtied += src->shared_blks_dirtied;
	dst->shared_blks_written += src->shared_blks_written;
	dst->local_blks_hit += src->local_blks_hit;
	dst->local_blks_read += src->local_blks_read;
	dst->local_blks_dirtied += src->local_blks_dirtied;
	dst->local_blks_written += src->local_blks_written;
	dst->temp_blks_read += src->temp_blks_read;
	dst->temp_blks_written += src->temp_blks_written;
	INSTR_TIME_ADD(dst->shared_blk_read_time, src->shared_blk_read_time);
	INSTR_TIME_ADD(dst->shared_blk_write_time, src->shared_blk_write_time);
	INSTR_TIME_ADD(dst->local_blk_read_time, src->local_blk_read_time);
	INSTR_TIME_ADD(dst->local_blk_write_time, src->local_blk_write_time);
	INSTR_TIME_ADD(dst->temp_blk_read_time, src->temp_blk_read_time);
	INSTR_TIME_ADD(dst->temp_blk_write_time, src->temp_blk_write_time);
}

static void
sync_bufusage_to_top(uint64 cur_sum)
{
	if (fast_stack_depth > 0)
	{
		CitracerFastFrame *top = &fast_stack[fast_stack_depth - 1];

		if (!top->has_buf_delta)
		{
			MemSet(&top->buf_delta, 0, sizeof(BufferUsage));
			top->has_buf_delta = true;
		}
		BufferUsageAccumDiff(&top->buf_delta, &pgBufferUsage, &stack_bufusage);
	}
	stack_bufusage = pgBufferUsage;
	stack_bufsum = cur_sum;
	stack_buf_valid = true;
}

int
citracer_fast_instr_stack_depth(void)
{
	return fast_stack_depth;
}

void
citracer_fast_instr_restore_stack(int saved_depth)
{
	if (saved_depth < 0)
		saved_depth = 0;
	if (saved_depth < fast_stack_depth)
		fast_stack_depth = saved_depth;
	if (fast_stack_depth == 0)
	{
		stack_timer_active = false;
		stack_buf_valid = false;
	}
}

void
citracer_fast_instr_install(QueryDesc *query_desc)
{
	ListCell *lc;

	if (query_desc == NULL || query_desc->planstate == NULL ||
		query_desc->estate == NULL)
		return;
	fast_instr_walker(query_desc->planstate, query_desc->planstate);
	foreach(lc, query_desc->estate->es_subplanstates)
	{
		PlanState *subps = (PlanState *) lfirst(lc);

		if (subps != NULL)
			fast_instr_walker(subps, NULL);
	}
}

void
citracer_fast_instr_finish(QueryDesc *query_desc)
{
	(void) query_desc;
}

static bool
fast_instr_walker(PlanState *ps, void *context)
{
	if (ps == NULL)
		return false;
	if (ps->instrument != NULL &&
		!ps->instrument->async_mode &&
		!ps->instrument->need_walusage &&
		ps->ExecProcNodeReal != NULL &&
		ps->ExecProcNode != citracer_exec_proc_node_root_first &&
		ps->ExecProcNode != citracer_exec_proc_node_root &&
		ps->ExecProcNode != citracer_exec_proc_node_child_first &&
		ps->ExecProcNode != citracer_exec_proc_node_child)
	{
		MemoryContext old_context = MemoryContextSwitchTo(ps->state->es_query_cxt);
		CitracerFastInstrument *fast = palloc0(sizeof(CitracerFastInstrument));

		MemoryContextSwitchTo(old_context);
		fast->instr = *ps->instrument;
		fast->magic = CITRACER_FAST_INSTR_MAGIC;
		fast->cycle_ticks = 0;
		fast->tsc_mult = get_tsc_mult();
		ps->instrument = &fast->instr;
		if (ps == (PlanState *) context)
			ps->ExecProcNode = citracer_exec_proc_node_root_first;
		else
			ps->ExecProcNode = citracer_exec_proc_node_child_first;
	}
	return planstate_tree_walker(ps, fast_instr_walker, context);
}

static TupleTableSlot *
citracer_exec_proc_node_root_first(PlanState *node)
{
	check_stack_depth();
	node->ExecProcNode = citracer_exec_proc_node_root;
	return citracer_exec_proc_node_root(node);
}

static TupleTableSlot *
citracer_exec_proc_node_child_first(PlanState *node)
{
	check_stack_depth();
	node->ExecProcNode = citracer_exec_proc_node_child;
	return citracer_exec_proc_node_child(node);
}

static inline TupleTableSlot *
exec_proc_node_common(PlanState *node, bool expect_root)
{
	CitracerFastInstrument *fast = (CitracerFastInstrument *) node->instrument;
	Instrumentation *instr = &fast->instr;
	TupleTableSlot *result;
	CitracerFastFrame *frame;
	uint64 tsc_mult;
	uint64 t0;
	uint64 t1;
	uint64 cur_sum;
	uint64 inclusive_ticks;
	bool need_timer;
	bool is_depth0;

	if (unlikely(fast_stack_depth >= CITRACER_FAST_STACK_MAX))
	{
		InstrStartNode(instr);
		result = node->ExecProcNodeReal(node);
		InstrStopNode(instr, TupIsNull(result) ? 0.0 : 1.0);
		return result;
	}

	need_timer = instr->need_timer;
	is_depth0 = expect_root ? likely(fast_stack_depth == 0) : unlikely(fast_stack_depth == 0);

	if (is_depth0)
	{
		cur_sum = bufusage_fingerprint(&pgBufferUsage);
		if (unlikely(!stack_buf_valid || cur_sum != stack_bufsum))
		{
			stack_bufusage = pgBufferUsage;
			stack_bufsum = cur_sum;
			stack_buf_valid = true;
		}
		tsc_mult = fast->tsc_mult;
		stack_tsc_mult = tsc_mult;
		stack_timer_active = need_timer;
		if (need_timer)
		{
			t0 = fast_read_ticks(tsc_mult);
			stack_last_tick = t0;
		}
	}
	else
	{
		tsc_mult = stack_tsc_mult;
		if (need_timer)
		{
			t0 = fast_read_ticks(tsc_mult);
			if (likely(stack_timer_active))
			{
				uint64 dt = t0 > stack_last_tick ? (t0 - stack_last_tick) : 0;

				fast_stack[fast_stack_depth - 1].self_ticks += dt;
			}
			else
				stack_timer_active = true;
			stack_last_tick = t0;
		}
		cur_sum = bufusage_fingerprint(&pgBufferUsage);
		if (unlikely(cur_sum != stack_bufsum))
			sync_bufusage_to_top(cur_sum);
	}

	frame = &fast_stack[fast_stack_depth++];
	frame->self_ticks = 0;
	frame->child_ticks = 0;
	frame->has_buf_delta = false;

	result = node->ExecProcNodeReal(node);

	if (need_timer)
	{
		uint64 leaf_dt;

		t1 = fast_read_ticks(tsc_mult);
		leaf_dt = t1 > stack_last_tick ? (t1 - stack_last_tick) : 0;
		inclusive_ticks = frame->self_ticks + frame->child_ticks + leaf_dt;
		stack_last_tick = t1;
	}
	else
		inclusive_ticks = 0;

	cur_sum = bufusage_fingerprint(&pgBufferUsage);
	if (unlikely(cur_sum != stack_bufsum))
		sync_bufusage_to_top(cur_sum);

	fast_stack_depth--;
	if (expect_root ? likely(fast_stack_depth == 0) : unlikely(fast_stack_depth == 0))
		stack_timer_active = false;

	if (need_timer)
	{
		if (!expect_root && likely(fast_stack_depth > 0))
			fast_stack[fast_stack_depth - 1].child_ticks += inclusive_ticks;
		else if (expect_root && unlikely(fast_stack_depth > 0))
			fast_stack[fast_stack_depth - 1].child_ticks += inclusive_ticks;

		if (unlikely(!instr->running))
		{
			fast->cycle_ticks = inclusive_ticks;
			instr->counter.ticks = fast_ticks_to_ns(fast->cycle_ticks, tsc_mult);
			instr->running = true;
			instr->firsttuple = (double) instr->counter.ticks / 1e9;
		}
		else
		{
			fast->cycle_ticks += inclusive_ticks;
			instr->counter.ticks = fast_ticks_to_ns(fast->cycle_ticks, tsc_mult);
		}
	}
	else if (unlikely(!instr->running))
	{
		instr->running = true;
		instr->firsttuple = 0.0;
	}

	if (unlikely(frame->has_buf_delta))
	{
		if (instr->need_bufusage)
			bufusage_add(&instr->bufusage, &frame->buf_delta);
		if (fast_stack_depth > 0)
		{
			CitracerFastFrame *parent = &fast_stack[fast_stack_depth - 1];

			if (!parent->has_buf_delta)
			{
				parent->buf_delta = frame->buf_delta;
				parent->has_buf_delta = true;
			}
			else
				bufusage_add(&parent->buf_delta, &frame->buf_delta);
		}
	}

	if (!TupIsNull(result))
		instr->tuplecount += 1.0;

	return result;
}

static TupleTableSlot *
citracer_exec_proc_node_root(PlanState *node)
{
	return exec_proc_node_common(node, true);
}

static TupleTableSlot *
citracer_exec_proc_node_child(PlanState *node)
{
	return exec_proc_node_common(node, false);
}
