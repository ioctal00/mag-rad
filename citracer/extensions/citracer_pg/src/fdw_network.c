#include "postgres.h"

#include <libpq-fe.h>

#include "access/htup_details.h"
#include "commands/explain.h"
#include "commands/explain_format.h"
#include "commands/explain_state.h"
#include "executor/execAsync.h"
#include "foreign/fdwapi.h"
#include "foreign/foreign.h"
#include "funcapi.h"
#include "nodes/nodeFuncs.h"
#include "utils/rel.h"

#include "citracer_pg.h"

#if PG_VERSION_NUM < 180000 || PG_VERSION_NUM >= 190000
#error "branch-scoped postgres_fdw network capture currently requires PostgreSQL 18"
#endif

/* PostgreSQL 18 postgres_fdw private state used only at its executor boundary. */
typedef struct PgFdwConnStateCompat
{
	AsyncRequest *pendingAreq;
} PgFdwConnStateCompat;

typedef struct PgFdwScanStateCompat
{
	Relation rel;
	TupleDesc tupdesc;
	AttInMetadata *attinmeta;
	char *query;
	List *retrieved_attrs;
	PGconn *conn;
	PgFdwConnStateCompat *conn_state;
	unsigned int cursor_number;
	bool cursor_exists;
	int numParams;
	FmgrInfo *param_flinfo;
	List *param_exprs;
	const char **param_values;
	HeapTuple *tuples;
	int num_tuples;
	int next_tuple;
	int fetch_ct_2;
	bool eof_reached;
	bool async_capable;
	MemoryContext batch_cxt;
	MemoryContext temp_cxt;
	int fetch_size;
} PgFdwScanStateCompat;

typedef struct CitracerFdwBranchState
{
	ForeignScanState *node;
	CitracerTcpCapture *capture;
	CitracerFdwBranchObservation *observation;
	FdwRoutine *original_routine;
	bool exclusive_server;
	bool sync_baseline_valid;
	CitracerTcpSocketSample sync_baseline;
	PGconn *cached_conn;
	int cached_fd;
	CitracerTcpSocketSample cached_meta;
	bool async_baseline_valid;
	CitracerTcpSocketSample async_baseline;
	struct CitracerFdwBranchState *next;
} CitracerFdwBranchState;

typedef struct CitracerWrappedFdwRoutine
{
	FdwRoutine pub;
	CitracerFdwBranchState *branch;
} CitracerWrappedFdwRoutine;

typedef struct CitracerActiveFdwFetch
{
	uint64 socket_cookie;
	bool cookie_observed;
	uint64 child_bytes_received;
	struct CitracerActiveFdwFetch *parent;
} CitracerActiveFdwFetch;

static CitracerFdwBranchState *branch_states = NULL;
static CitracerActiveFdwFetch *active_fdw_fetches = NULL;

static bool install_branch_walker(PlanState *plan_state, void *context);
static void install_branch(ForeignScanState *node,
						   CitracerTcpCapture *capture);
static bool is_postgres_fdw_scan(ForeignScanState *node, Oid *server_oid);
static CitracerFdwBranchState *branch_for_node(ForeignScanState *node);
static CitracerFdwBranchState *branch_for_request(AsyncRequest *request);
static PgFdwScanStateCompat *fdw_scan_state(CitracerFdwBranchState *branch);
static bool sample_branch(CitracerFdwBranchState *branch,
						  CitracerTcpSocketSample *sample);
static void accumulate_sample_delta(CitracerFdwBranchState *branch,
								const CitracerTcpSocketSample *before,
								const CitracerTcpSocketSample *after);
static void accumulate_sample_delta_nested(CitracerFdwBranchState *branch,
									   const CitracerTcpSocketSample *before,
									   const CitracerTcpSocketSample *after,
									   uint64 child_bytes_received);
static AsyncRequest *pending_request(CitracerFdwBranchState *branch);
static void begin_async_batch(CitracerFdwBranchState *branch,
							  const CitracerTcpSocketSample *baseline,
							  bool exact_baseline);
static void finish_async_batch(CitracerFdwBranchState *branch,
							   const CitracerTcpSocketSample *sample,
							   bool record_fetched_rows);

static TupleTableSlot *citracer_iterate_foreign_scan(ForeignScanState *node);
static void citracer_rescan_foreign_scan(ForeignScanState *node);
static void citracer_explain_foreign_scan(ForeignScanState *node,
								  ExplainState *explain_state);
static void citracer_foreign_async_request(AsyncRequest *request);
static void citracer_foreign_async_configure_wait(AsyncRequest *request);
static void citracer_foreign_async_notify(AsyncRequest *request);

void
citracer_fdw_network_install(QueryDesc *query_desc, CitracerTcpCapture *capture)
{
	CitracerFdwBranchState *branch;

	if (query_desc == NULL || query_desc->planstate == NULL || capture == NULL ||
		!capture->enabled || !capture->supported)
		return;
	install_branch_walker(query_desc->planstate, capture);

	/*
	 * When a ForeignScan branch is the sole branch targeting its server_oid
	 * in this query (and no branches were dropped), per-batch TCP deltas
	 * telescope identically into (final - first_fetch_baseline), cutting
	 * O(N_fetches) syscalls to 2 total.
	 */
	if (capture->dropped_branches == 0)
	{
		for (branch = branch_states; branch != NULL; branch = branch->next)
		{
			CitracerFdwBranchState *other;
			uint32 sharing = 0;

			if (branch->capture != capture)
				continue;
			for (other = branch_states; other != NULL; other = other->next)
			{
				if (other->capture == capture &&
					other->observation->server_oid == branch->observation->server_oid)
					sharing++;
			}
			branch->exclusive_server = (sharing == 1);
		}
	}
}

void
citracer_fdw_network_finish(CitracerTcpCapture *capture)
{
	CitracerFdwBranchState *branch;

	for (branch = branch_states; branch != NULL; branch = branch->next)
	{
		CitracerTcpSocketSample sample;

		if (branch->capture != capture)
			continue;
		if (branch->sync_baseline_valid)
		{
			if (sample_branch(branch, &sample))
				accumulate_sample_delta(branch, &branch->sync_baseline, &sample);
			else
				branch->observation->coverage_complete = false;
			branch->sync_baseline_valid = false;
		}
		if (branch->async_baseline_valid)
		{
			if (sample_branch(branch, &sample))
				finish_async_batch(branch, &sample, false);
			branch->observation->coverage_complete = false;
			branch->async_baseline_valid = false;
		}
	}
}

void
citracer_fdw_network_cleanup(CitracerTcpCapture *capture)
{
	CitracerFdwBranchState **link = &branch_states;

	while (*link != NULL)
	{
		CitracerFdwBranchState *branch = *link;

		if (branch->capture == capture)
			*link = branch->next;
		else
			link = &branch->next;
	}
}

static bool
install_branch_walker(PlanState *plan_state, void *context)
{
	if (plan_state == NULL)
		return false;
	if (IsA(plan_state, ForeignScanState))
		install_branch((ForeignScanState *) plan_state,
					   (CitracerTcpCapture *) context);
	return planstate_tree_walker(plan_state, install_branch_walker, context);
}

static void
install_branch(ForeignScanState *node, CitracerTcpCapture *capture)
{
	MemoryContext old_context;
	CitracerFdwBranchObservation *observation;
	CitracerFdwBranchState *branch;
	PgFdwScanStateCompat *scan_state;
	CitracerWrappedFdwRoutine *wrapped;
	FdwRoutine *wrapped_routine;
	Oid server_oid = InvalidOid;

	/* Multiple subplan references can reach the same executor node. Keep
	 * the first wrapper and its original FDW callbacks for that node. */
	if (branch_for_node(node) != NULL || !is_postgres_fdw_scan(node, &server_oid))
		return;
	if (capture->branch_count >= CITRACER_MAX_FDW_BRANCHES)
	{
		capture->dropped_branches++;
		return;
	}
	old_context = MemoryContextSwitchTo(node->ss.ps.state->es_query_cxt);
	branch = palloc0(sizeof(*branch));
	wrapped = palloc(sizeof(*wrapped));
	memcpy(&wrapped->pub, node->fdwroutine, sizeof(FdwRoutine));
	wrapped->branch = branch;
	wrapped_routine = &wrapped->pub;
	MemoryContextSwitchTo(old_context);

	observation = &capture->branches[capture->branch_count++];
	snprintf(observation->branch_id, sizeof(observation->branch_id),
			 "fdw-branch-%u", capture->branch_count);
	observation->server_oid = server_oid;
	observation->coverage_complete = true;
	scan_state = (PgFdwScanStateCompat *) node->fdw_state;
	if (scan_state != NULL)
	{
		observation->cursor_number = scan_state->cursor_number;
		observation->async_capable = scan_state->async_capable;
		observation->fetch_size = scan_state->fetch_size;
	}

	branch->node = node;
	branch->capture = capture;
	branch->observation = observation;
	branch->original_routine = node->fdwroutine;
	branch->next = branch_states;
	branch_states = branch;

	wrapped_routine->IterateForeignScan = citracer_iterate_foreign_scan;
	wrapped_routine->ReScanForeignScan = citracer_rescan_foreign_scan;
	wrapped_routine->ExplainForeignScan = citracer_explain_foreign_scan;
	if (wrapped_routine->ForeignAsyncRequest != NULL)
		wrapped_routine->ForeignAsyncRequest = citracer_foreign_async_request;
	if (wrapped_routine->ForeignAsyncConfigureWait != NULL)
		wrapped_routine->ForeignAsyncConfigureWait =
			citracer_foreign_async_configure_wait;
	if (wrapped_routine->ForeignAsyncNotify != NULL)
		wrapped_routine->ForeignAsyncNotify = citracer_foreign_async_notify;
	node->fdwroutine = wrapped_routine;
}

static bool
is_postgres_fdw_scan(ForeignScanState *node, Oid *server_oid)
{
	ForeignScan *scan;
	ForeignServer *server;
	ForeignDataWrapper *wrapper;

	if (node == NULL || node->fdwroutine == NULL || node->fdw_state == NULL)
		return false;
	scan = (ForeignScan *) node->ss.ps.plan;
	if (scan == NULL || !OidIsValid(scan->fs_server) || scan->operation != CMD_SELECT)
		return false;
	server = GetForeignServer(scan->fs_server);
	wrapper = GetForeignDataWrapper(server->fdwid);
	if (wrapper == NULL || strcmp(wrapper->fdwname, "postgres_fdw") != 0)
		return false;
	*server_oid = scan->fs_server;
	return true;
}

static CitracerFdwBranchState *
branch_for_node(ForeignScanState *node)
{
	if (node == NULL || node->fdwroutine == NULL)
		return NULL;
	if (node->fdwroutine->IterateForeignScan == citracer_iterate_foreign_scan)
		return ((CitracerWrappedFdwRoutine *) node->fdwroutine)->branch;
	return NULL;
}

static CitracerFdwBranchState *
branch_for_request(AsyncRequest *request)
{
	return request == NULL ? NULL :
		branch_for_node((ForeignScanState *) request->requestee);
}

static PgFdwScanStateCompat *
fdw_scan_state(CitracerFdwBranchState *branch)
{
	return branch == NULL ? NULL :
		(PgFdwScanStateCompat *) branch->node->fdw_state;
}

static bool
sample_branch(CitracerFdwBranchState *branch, CitracerTcpSocketSample *sample)
{
	PgFdwScanStateCompat *scan_state = fdw_scan_state(branch);
	int socket_fd;

	if (scan_state == NULL || scan_state->conn == NULL)
	{
		branch->observation->sample_error_count++;
		branch->observation->coverage_complete = false;
		return false;
	}
	if (scan_state->cursor_number > 0)
		branch->observation->cursor_number = scan_state->cursor_number;
	socket_fd = PQsocket(scan_state->conn);
	if (socket_fd < 0)
	{
		branch->observation->sample_error_count++;
		branch->observation->coverage_complete = false;
		return false;
	}
	if (branch->cached_conn == scan_state->conn &&
		branch->cached_fd == socket_fd &&
		branch->cached_meta.valid)
	{
		*sample = branch->cached_meta;
		if (citracer_tcp_sample_counters_only(
				socket_fd, sample, &branch->observation->sample_error_count))
			return true;
		branch->cached_meta.valid = false;
	}
	if (!citracer_tcp_sample_socket(
			socket_fd, sample, &branch->observation->sample_error_count))
	{
		branch->observation->coverage_complete = false;
		return false;
	}
	branch->cached_conn = scan_state->conn;
	branch->cached_fd = socket_fd;
	branch->cached_meta = *sample;
	return true;
}

static void
propagate_bytes_to_parent_frame(const CitracerTcpSocketSample *sample,
								uint64 total_bytes)
{
	CitracerActiveFdwFetch *frame;

	if (sample == NULL || !sample->cookie_observed || total_bytes == 0)
		return;
	for (frame = active_fdw_fetches; frame != NULL; frame = frame->parent)
	{
		if (frame->cookie_observed &&
			frame->socket_cookie == sample->socket_cookie)
		{
			frame->child_bytes_received += total_bytes;
			return;
		}
	}
}

static void
accumulate_sample_delta_nested(CitracerFdwBranchState *branch,
							   const CitracerTcpSocketSample *before,
							   const CitracerTcpSocketSample *after,
							   uint64 child_bytes_received)
{
	uint64 total_delta;
	uint64 own_delta;

	if (!citracer_tcp_received_delta(before, after, &total_delta))
	{
		branch->observation->sample_error_count++;
		branch->observation->coverage_complete = false;
		return;
	}
	if (child_bytes_received > total_delta)
	{
		branch->observation->coverage_complete = false;
		own_delta = 0;
	}
	else
		own_delta = total_delta - child_bytes_received;
	branch->observation->bytes_received += own_delta;
	branch->observation->socket = *after;
	propagate_bytes_to_parent_frame(after, total_delta);
}

static void
accumulate_sample_delta(CitracerFdwBranchState *branch,
						const CitracerTcpSocketSample *before,
						const CitracerTcpSocketSample *after)
{
	accumulate_sample_delta_nested(branch, before, after, 0);
}

static AsyncRequest *
pending_request(CitracerFdwBranchState *branch)
{
	PgFdwScanStateCompat *scan_state = fdw_scan_state(branch);

	if (scan_state == NULL || scan_state->conn_state == NULL)
		return NULL;
	return scan_state->conn_state->pendingAreq;
}

static void
begin_async_batch(CitracerFdwBranchState *branch,
				  const CitracerTcpSocketSample *baseline,
				  bool exact_baseline)
{
	if (branch == NULL || baseline == NULL || !baseline->valid)
		return;
	branch->async_baseline = *baseline;
	branch->async_baseline_valid = true;
	branch->observation->fetch_batch_count++;
	if (!exact_baseline)
	{
		branch->observation->async_handoff_count++;
		branch->observation->coverage_complete = false;
	}
}

static void
finish_async_batch(CitracerFdwBranchState *branch,
				   const CitracerTcpSocketSample *sample,
				   bool record_fetched_rows)
{
	if (branch == NULL || !branch->async_baseline_valid)
		return;
	if (record_fetched_rows)
	{
		PgFdwScanStateCompat *scan_state = fdw_scan_state(branch);

		if (scan_state != NULL && scan_state->num_tuples > 0)
			branch->observation->fetched_rows += (uint64) scan_state->num_tuples;
	}
	accumulate_sample_delta(branch, &branch->async_baseline, sample);
	branch->async_baseline_valid = false;
}

static TupleTableSlot *
citracer_iterate_foreign_scan(ForeignScanState *node)
{
	CitracerFdwBranchState *branch = branch_for_node(node);
	PgFdwScanStateCompat *scan_state;
	TupleTableSlot *result;
	bool will_fetch;
	bool sampled_before = false;
	bool use_exclusive = false;
	bool frame_pushed = false;
	CitracerTcpSocketSample before;
	CitracerTcpSocketSample after;
	CitracerActiveFdwFetch fetch_frame;

	if (unlikely(branch == NULL || branch->original_routine->IterateForeignScan == NULL))
		elog(ERROR, "citracer_pg lost postgres_fdw branch state");
	scan_state = (PgFdwScanStateCompat *) node->fdw_state;

	/* Fast path: returning a buffered tuple requires no network I/O or PG_TRY. */
	if (likely(scan_state != NULL && !scan_state->async_capable &&
			   scan_state->cursor_exists &&
			   scan_state->next_tuple < scan_state->num_tuples))
		return branch->original_routine->IterateForeignScan(node);

	will_fetch = scan_state != NULL && !scan_state->async_capable &&
		(!scan_state->cursor_exists ||
		 (scan_state->next_tuple >= scan_state->num_tuples &&
		  !scan_state->eof_reached));
	if (will_fetch)
	{
		use_exclusive = branch->exclusive_server &&
			(!branch->sync_baseline_valid || scan_state->conn == branch->cached_conn);
		if (use_exclusive)
		{
			if (!branch->sync_baseline_valid)
			{
				if (sample_branch(branch, &branch->sync_baseline))
					branch->sync_baseline_valid = true;
			}
		}
		else
		{
			if (branch->sync_baseline_valid)
			{
				if (sample_branch(branch, &after))
					accumulate_sample_delta(branch, &branch->sync_baseline, &after);
				branch->sync_baseline_valid = false;
			}
			sampled_before = sample_branch(branch, &before);
		}
	}
	if (will_fetch && !use_exclusive && sampled_before)
	{
		fetch_frame.socket_cookie = before.socket_cookie;
		fetch_frame.cookie_observed = before.cookie_observed;
		fetch_frame.child_bytes_received = 0;
		fetch_frame.parent = active_fdw_fetches;
		active_fdw_fetches = &fetch_frame;
		frame_pushed = true;
	}
	PG_TRY();
	{
		result = branch->original_routine->IterateForeignScan(node);
	}
	PG_CATCH();
	{
		if (frame_pushed)
			active_fdw_fetches = fetch_frame.parent;
		branch->observation->coverage_complete = false;
		PG_RE_THROW();
	}
	PG_END_TRY();
	if (frame_pushed)
		active_fdw_fetches = fetch_frame.parent;
	if (will_fetch)
	{
		branch->observation->fetch_batch_count++;
		if (scan_state->num_tuples > 0)
			branch->observation->fetched_rows += (uint64) scan_state->num_tuples;
		if (scan_state->cursor_number > 0)
			branch->observation->cursor_number = scan_state->cursor_number;
		if (!use_exclusive && sampled_before && sample_branch(branch, &after))
			accumulate_sample_delta_nested(branch, &before, &after,
										   frame_pushed ? fetch_frame.child_bytes_received : 0);
	}
	return result;
}

static void
citracer_rescan_foreign_scan(ForeignScanState *node)
{
	CitracerFdwBranchState *branch = branch_for_node(node);
	PgFdwScanStateCompat *scan_state;
	AsyncRequest *pending_before;
	bool will_close_remote;
	bool use_exclusive = false;
	bool sampled_before = false;
	bool mixed_pending_async = false;
	bool frame_pushed = false;
	CitracerTcpSocketSample before;
	CitracerTcpSocketSample after;
	CitracerActiveFdwFetch fetch_frame;

	if (unlikely(branch == NULL || branch->original_routine->ReScanForeignScan == NULL))
		elog(ERROR, "citracer_pg lost postgres_fdw rescan callback");
	scan_state = (PgFdwScanStateCompat *) node->fdw_state;
	/*
	 * postgresReScanForeignScan skips remote I/O when no cursor exists or when
	 * parameters did not change and all rows fit in the first fetch batch
	 * (fetch_ct_2 < 2).  Otherwise it closes the remote cursor over TCP.
	 */
	will_close_remote = scan_state != NULL && scan_state->cursor_exists &&
		!branch->async_baseline_valid &&
		(node->ss.ps.chgParam != NULL || scan_state->fetch_ct_2 >= 2);
	if (!will_close_remote)
	{
		bool is_local_buffer_rescan = scan_state != NULL &&
			scan_state->cursor_exists &&
			node->ss.ps.chgParam == NULL &&
			scan_state->fetch_ct_2 < 2;

		branch->original_routine->ReScanForeignScan(node);
		branch->observation->rescan_count++;
		if (is_local_buffer_rescan)
			branch->observation->local_rescan_count++;
		return;
	}

	/*
	 * On a shared async connection, postgresReScanForeignScan -> pgfdw_exec_query
	 * drains a sibling branch's conn_state->pendingAreq before sending CLOSE c%u
	 * without invoking ForeignAsyncNotify.  Never double-count or attribute those
	 * mixed socket bytes; invalidate both baselines and flag incomplete coverage.
	 */
	pending_before = pending_request(branch);
	if (pending_before != NULL)
	{
		CitracerFdwBranchState *previous = branch_for_request(pending_before);

		mixed_pending_async = true;
		branch->observation->coverage_complete = false;
		if (previous != NULL)
		{
			previous->observation->coverage_complete = false;
			previous->async_baseline_valid = false;
		}
	}

	use_exclusive = !mixed_pending_async && branch->exclusive_server &&
		!scan_state->async_capable &&
		(!branch->sync_baseline_valid || scan_state->conn == branch->cached_conn);
	if (use_exclusive)
	{
		if (!branch->sync_baseline_valid)
		{
			if (sample_branch(branch, &branch->sync_baseline))
				branch->sync_baseline_valid = true;
		}
	}
	else if (!mixed_pending_async)
	{
		if (branch->sync_baseline_valid)
		{
			if (sample_branch(branch, &after))
				accumulate_sample_delta(branch, &branch->sync_baseline, &after);
			branch->sync_baseline_valid = false;
		}
		sampled_before = sample_branch(branch, &before);
	}
	if (!use_exclusive && !mixed_pending_async && sampled_before)
	{
		fetch_frame.socket_cookie = before.socket_cookie;
		fetch_frame.cookie_observed = before.cookie_observed;
		fetch_frame.child_bytes_received = 0;
		fetch_frame.parent = active_fdw_fetches;
		active_fdw_fetches = &fetch_frame;
		frame_pushed = true;
	}
	PG_TRY();
	{
		branch->original_routine->ReScanForeignScan(node);
	}
	PG_CATCH();
	{
		if (frame_pushed)
			active_fdw_fetches = fetch_frame.parent;
		branch->observation->coverage_complete = false;
		PG_RE_THROW();
	}
	PG_END_TRY();
	if (frame_pushed)
		active_fdw_fetches = fetch_frame.parent;
	if (!use_exclusive && !mixed_pending_async && sampled_before &&
		sample_branch(branch, &after))
		accumulate_sample_delta_nested(branch, &before, &after,
									   frame_pushed ? fetch_frame.child_bytes_received : 0);
	branch->observation->rescan_count++;
}

static void
citracer_explain_foreign_scan(ForeignScanState *node,
							  ExplainState *explain_state)
{
	CitracerFdwBranchState *branch = branch_for_node(node);

	if (branch == NULL)
		elog(ERROR, "citracer_pg lost postgres_fdw explain callback");
	if (branch->original_routine->ExplainForeignScan != NULL)
		branch->original_routine->ExplainForeignScan(node, explain_state);
	ExplainPropertyText("Citracer Branch ID",
					branch->observation->branch_id, explain_state);
	{
		PgFdwScanStateCompat *scan_state = fdw_scan_state(branch);

		if (scan_state != NULL && scan_state->cursor_number > 0)
			ExplainPropertyInteger("Citracer Cursor Number", NULL,
							   scan_state->cursor_number, explain_state);
	}
}

static void
citracer_foreign_async_request(AsyncRequest *request)
{
	CitracerFdwBranchState *branch = branch_for_request(request);
	CitracerTcpSocketSample before;
	bool sampled_before;
	AsyncRequest *pending_before;

	if (branch == NULL || branch->original_routine->ForeignAsyncRequest == NULL)
		elog(ERROR, "citracer_pg lost postgres_fdw async request callback");
	pending_before = pending_request(branch);
	sampled_before = sample_branch(branch, &before);
	branch->original_routine->ForeignAsyncRequest(request);
	if (pending_before != request && pending_request(branch) == request &&
		sampled_before && !branch->async_baseline_valid)
		begin_async_batch(branch, &before, true);
}

static void
citracer_foreign_async_configure_wait(AsyncRequest *request)
{
	CitracerFdwBranchState *current = branch_for_request(request);
	CitracerFdwBranchState *previous;
	AsyncRequest *pending_before;
	AsyncRequest *pending_after;
	CitracerTcpSocketSample before;
	CitracerTcpSocketSample after;
	bool sampled_before;
	bool sampled_after;

	if (current == NULL ||
		current->original_routine->ForeignAsyncConfigureWait == NULL)
		elog(ERROR, "citracer_pg lost postgres_fdw async wait callback");
	pending_before = pending_request(current);
	previous = branch_for_request(pending_before);
	sampled_before = sample_branch(current, &before);
	current->original_routine->ForeignAsyncConfigureWait(request);
	sampled_after = sample_branch(current, &after);
	pending_after = pending_request(current);

	if (previous != NULL && previous->async_baseline_valid && sampled_after &&
		pending_before != pending_after)
		finish_async_batch(previous, &after, true);
	if (pending_after != NULL)
	{
		CitracerFdwBranchState *next = branch_for_request(pending_after);

		if (next != NULL && !next->async_baseline_valid)
		{
			if (pending_before == NULL && sampled_before)
				begin_async_batch(next, &before, true);
			else if (sampled_after)
				begin_async_batch(next, &after, false);
		}
	}
}

static void
citracer_foreign_async_notify(AsyncRequest *request)
{
	CitracerFdwBranchState *branch = branch_for_request(request);
	AsyncRequest *pending_before;
	AsyncRequest *pending_after;
	CitracerTcpSocketSample after;
	bool sampled_after;

	if (branch == NULL || branch->original_routine->ForeignAsyncNotify == NULL)
		elog(ERROR, "citracer_pg lost postgres_fdw async notify callback");
	pending_before = pending_request(branch);
	branch->original_routine->ForeignAsyncNotify(request);
	sampled_after = sample_branch(branch, &after);
	pending_after = pending_request(branch);
	if (pending_before == request && branch->async_baseline_valid && sampled_after)
		finish_async_batch(branch, &after, true);
	if (pending_after == request && sampled_after && !branch->async_baseline_valid)
		begin_async_batch(branch, &after, true);
}
