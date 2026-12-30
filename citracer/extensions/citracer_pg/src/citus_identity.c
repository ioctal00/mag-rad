#include "postgres.h"

#include "catalog/pg_type_d.h"
#include "miscadmin.h"
#include "nodes/makefuncs.h"
#include "parser/parse_func.h"
#include "utils/lsyscache.h"

#include "citracer_pg.h"

static Oid citus_backend_gpid_oid = InvalidOid;
static bool citus_backend_gpid_unavailable = false;
static bool cached_gpid_valid = false;
static int cached_gpid_pid = 0;
static uint64 cached_gpid_value = 0;

/* Read Citus' public SQL identity without linking to a private Citus symbol. */
void
citracer_citus_identity(CitracerCitusIdentity *identity)
{
	Oid return_type;
	volatile Datum value = 0;
	volatile bool invocation_failed = false;

	if (cached_gpid_valid && cached_gpid_pid == MyProcPid)
	{
		identity->available = true;
		identity->global_pid = cached_gpid_value;
		identity->source = "pg_catalog.citus_backend_gpid";
		return;
	}

	MemSet(identity, 0, sizeof(*identity));
	identity->source = "unavailable";
	if (citus_backend_gpid_unavailable)
		return;

	if (!OidIsValid(citus_backend_gpid_oid))
	{
		List *function_name = list_make2(makeString("pg_catalog"),
										  makeString("citus_backend_gpid"));

		citus_backend_gpid_oid = LookupFuncName(function_name, 0, NULL, true);
		list_free_deep(function_name);
		if (!OidIsValid(citus_backend_gpid_oid))
		{
			citus_backend_gpid_unavailable = true;
			return;
		}
		return_type = get_func_rettype(citus_backend_gpid_oid);
		if (return_type != INT8OID)
		{
			citus_backend_gpid_oid = InvalidOid;
			citus_backend_gpid_unavailable = true;
			identity->source = "incompatible_return_type";
			return;
		}
	}

	PG_TRY();
	{
		value = OidFunctionCall0(citus_backend_gpid_oid);
		identity->global_pid = DatumGetUInt64(value);
	}
	PG_CATCH();
	{
		FlushErrorState();
		invocation_failed = true;
	}
	PG_END_TRY();
	if (invocation_failed)
	{
		identity->source = "invocation_error";
		return;
	}
	if (identity->global_pid == 0)
	{
		identity->source = "invalid_zero";
		return;
	}
	cached_gpid_valid = true;
	cached_gpid_pid = MyProcPid;
	cached_gpid_value = identity->global_pid;
	identity->available = true;
	identity->source = "pg_catalog.citus_backend_gpid";
}
