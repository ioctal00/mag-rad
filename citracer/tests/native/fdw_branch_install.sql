\set ON_ERROR_STOP on
BEGIN;
CREATE EXTENSION IF NOT EXISTS postgres_fdw;
SELECT current_database() AS db, current_setting('port') AS port,
       split_part(current_setting('unix_socket_directories'), ',', 1) AS socket
\gset
CREATE SERVER citracer_fdw_registration_test FOREIGN DATA WRAPPER postgres_fdw
    OPTIONS (host :'socket', port :'port', dbname :'db');
CREATE USER MAPPING FOR CURRENT_USER SERVER citracer_fdw_registration_test;
CREATE FOREIGN TABLE pg_temp.citracer_test_classes (relname name)
    SERVER citracer_fdw_registration_test
    OPTIONS (schema_name 'pg_catalog', table_name 'pg_class');
CREATE FUNCTION pg_temp.test_citracer_fdw_branch_install(text, text) RETURNS boolean
    AS :'probe_lib', 'test_citracer_fdw_branch_install' LANGUAGE C STRICT;

DECLARE registration_a CURSOR FOR SELECT relname FROM pg_temp.citracer_test_classes;
DECLARE registration_b CURSOR FOR SELECT relname FROM pg_temp.citracer_test_classes;
DO $$
BEGIN
    IF NOT pg_temp.test_citracer_fdw_branch_install('registration_a', 'registration_b') THEN
        RAISE EXCEPTION 'FDW registration must preserve each distinct scan and its callbacks';
    END IF;
END
$$;
CLOSE registration_a;
CLOSE registration_b;
ROLLBACK;
