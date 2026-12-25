-- Regression for the SIGSEGV of 2026-12-05 (EU coordinator, CLOSE c1).
--
-- Run on a Citus 14 coordinator with citracer_pg preloaded and at least one
-- worker. A traced FDW-style cursor over a query with two Citus subplans makes
-- Citracer serialize the top-level plan at ExecutorEnd. Citus prints the
-- subplans by running nested executors, whose ExecutorEnd serializes again.
-- Before the fix the nested serialization installed Citracer's per-node
-- EXPLAIN hook as its own predecessor, recursed until stack overflow and
-- crashed the backend at CLOSE. A crash ends this script with a lost
-- connection; success prints "citus subplan explain reentrancy passed".
\set ON_ERROR_STOP on
SET client_min_messages = warning;
DROP SCHEMA IF EXISTS citracer_reentrancy_test CASCADE;
CREATE SCHEMA citracer_reentrancy_test;
SET search_path = citracer_reentrancy_test;
CREATE TABLE users (user_id bigint PRIMARY KEY);
CREATE TABLE events (tenant_id int, user_id bigint);
SELECT create_distributed_table('users', 'user_id');
SELECT create_distributed_table('events', 'tenant_id');
INSERT INTO users SELECT g FROM generate_series(1, 1000) g;
INSERT INTO events SELECT g % 50, g % 1000 + 1 FROM generate_series(1, 5000) g;
-- The MATERIALIZED CTE is broadcast as subplan 1; the view aggregate becomes
-- subplan 2, read by the outer query through read_intermediate_result.
CREATE VIEW joined(n) AS
WITH limited AS MATERIALIZED (
    SELECT user_id FROM events ORDER BY tenant_id, user_id LIMIT 3)
SELECT count(*) FROM users u JOIN limited l ON l.user_id = u.user_id;
RESET search_path;

-- The same statements postgres_fdw sends for a foreign scan.
SET application_name = 'citracer-trace:0123456789abcdef0123456789abcdef';
SET citus.explain_all_tasks = on;
START TRANSACTION ISOLATION LEVEL REPEATABLE READ;
DECLARE c1 CURSOR FOR SELECT n FROM citracer_reentrancy_test.joined;
FETCH 100 FROM c1;
CLOSE c1;
COMMIT TRANSACTION;

-- A user EXPLAIN ANALYZE in a traced session must not carry Citracer fields.
DO $$
DECLARE
    plan text;
BEGIN
    EXECUTE 'EXPLAIN (ANALYZE, FORMAT JSON) SELECT n FROM citracer_reentrancy_test.joined'
        INTO plan;
    IF plan LIKE '%Citracer%' THEN
        RAISE EXCEPTION 'user EXPLAIN output contains Citracer fields';
    END IF;
END
$$;
RESET application_name;
RESET citus.explain_all_tasks;

DROP SCHEMA citracer_reentrancy_test CASCADE;
\echo citus subplan explain reentrancy passed
