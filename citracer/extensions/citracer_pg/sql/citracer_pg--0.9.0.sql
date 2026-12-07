CREATE FUNCTION citracer_pg_version()
RETURNS text
AS 'MODULE_PATHNAME', 'citracer_pg_version'
LANGUAGE C IMMUTABLE PARALLEL SAFE;

CREATE FUNCTION citracer_capture_capabilities()
RETURNS text
AS 'MODULE_PATHNAME', 'citracer_capture_capabilities_sql'
LANGUAGE C STABLE PARALLEL SAFE;

CREATE FUNCTION citracer_capture_window_start(
  capture_id text,
  ttl_seconds integer,
  include_untraced boolean,
  include_citus_internal boolean
)
RETURNS text
AS 'MODULE_PATHNAME', 'citracer_capture_window_start_sql'
LANGUAGE C VOLATILE PARALLEL UNSAFE SECURITY DEFINER
SET search_path = pg_catalog;

CREATE FUNCTION citracer_capture_window_stop(capture_id text)
RETURNS text
AS 'MODULE_PATHNAME', 'citracer_capture_window_stop_sql'
LANGUAGE C VOLATILE PARALLEL UNSAFE SECURITY DEFINER
SET search_path = pg_catalog;

CREATE FUNCTION citracer_capture_window_status()
RETURNS text
AS 'MODULE_PATHNAME', 'citracer_capture_window_status_sql'
LANGUAGE C VOLATILE PARALLEL UNSAFE SECURITY DEFINER
SET search_path = pg_catalog;

REVOKE ALL ON FUNCTION citracer_capture_window_start(text, integer, boolean, boolean)
FROM PUBLIC;
REVOKE ALL ON FUNCTION citracer_capture_window_stop(text) FROM PUBLIC;
REVOKE ALL ON FUNCTION citracer_capture_window_status() FROM PUBLIC;
