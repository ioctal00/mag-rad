CREATE OR REPLACE FUNCTION citracer_pg_version()
RETURNS text
AS 'MODULE_PATHNAME', 'citracer_pg_version'
LANGUAGE C IMMUTABLE PARALLEL SAFE;

CREATE OR REPLACE FUNCTION citracer_capture_capabilities()
RETURNS text
AS 'MODULE_PATHNAME', 'citracer_capture_capabilities_sql'
LANGUAGE C STABLE PARALLEL SAFE;
