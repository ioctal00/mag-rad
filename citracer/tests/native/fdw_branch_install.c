/* Test-only SQL function for PostgreSQL 18. Inspect registrations without
 * dispatching through them, then return both open cursors to their owner. */
#include "postgres.h"

#include "foreign/fdwapi.h"
#include "utils/builtins.h"
#include "utils/portal.h"

#include "citracer_pg.h"

PG_MODULE_MAGIC;
PG_FUNCTION_INFO_V1(test_citracer_fdw_branch_install);

static QueryDesc *
foreign_cursor(text *name)
{
	Portal portal = GetPortalByName(text_to_cstring(name));

	if (portal == NULL || portal->queryDesc == NULL ||
		!IsA(portal->queryDesc->planstate, ForeignScanState))
		elog(ERROR, "test requires an open cursor with a Foreign Scan root");
	return portal->queryDesc;
}

Datum
test_citracer_fdw_branch_install(PG_FUNCTION_ARGS)
{
	QueryDesc *first = foreign_cursor(PG_GETARG_TEXT_PP(0));
	QueryDesc *second = foreign_cursor(PG_GETARG_TEXT_PP(1));
	ForeignScanState *a = (ForeignScanState *) first->planstate;
	ForeignScanState *b = (ForeignScanState *) second->planstate;
	FdwRoutine *original_a = a->fdwroutine;
	FdwRoutine *original_b = b->fdwroutine;
	CitracerTcpCapture *capture = palloc0(sizeof(*capture));
	bool passed = false;

	capture->enabled = capture->supported = true;
	PG_TRY();
	{
		FdwRoutine *wrapped_a;

		citracer_fdw_network_install(first, capture);
		wrapped_a = a->fdwroutine;
		citracer_fdw_network_install(first, capture);
		citracer_fdw_network_install(second, capture);
		passed = wrapped_a != original_a && a->fdwroutine == wrapped_a &&
			b->fdwroutine != original_b && b->fdwroutine != wrapped_a &&
			capture->branch_count == 2 &&
			strcmp(capture->branches[0].branch_id, "fdw-branch-1") == 0 &&
			strcmp(capture->branches[1].branch_id, "fdw-branch-2") == 0;

		/* A known scan is still accounted for when the observation array is full. */
		capture->branch_count = CITRACER_MAX_FDW_BRANCHES;
		citracer_fdw_network_install(first, capture);
		passed = passed && capture->dropped_branches == 0;
	}
	PG_FINALLY();
	{
		a->fdwroutine = original_a;
		b->fdwroutine = original_b;
		citracer_fdw_network_cleanup(capture);
	}
	PG_END_TRY();
	PG_RETURN_BOOL(passed);
}
