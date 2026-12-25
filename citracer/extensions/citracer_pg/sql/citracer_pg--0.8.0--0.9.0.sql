CREATE FUNCTION citracer_capture_capabilities()
RETURNS text
AS 'MODULE_PATHNAME', 'citracer_capture_capabilities_sql'
LANGUAGE C STABLE PARALLEL SAFE;
