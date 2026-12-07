PRAGMA foreign_keys = ON;
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY, corpus TEXT NOT NULL, case_id TEXT NOT NULL, phase TEXT NOT NULL,
    family TEXT, question_id TEXT, variant TEXT, state_id TEXT, repetition TEXT, profile TEXT,
    dataset_snapshot TEXT, schema_name TEXT, scale TEXT, wan_delay_ms TEXT, fetch_size TEXT,
    gac_work_mem_kb TEXT, regional_work_mem_kb TEXT, worker_work_mem_kb TEXT,
    topology TEXT, observed_regions TEXT, sql_text TEXT, sql_sha256 TEXT, sql_source TEXT,
    session_settings TEXT, historical_quality TEXT NOT NULL, quality TEXT NOT NULL,
    quality_source TEXT NOT NULL, quality_detail TEXT, evidence_path TEXT NOT NULL,
    evidence_member TEXT, evidence_kind TEXT NOT NULL, evidence_sha256 TEXT NOT NULL
);
CREATE TABLE assets (
    run_id TEXT NOT NULL REFERENCES runs, path TEXT NOT NULL, corpus TEXT, case_id TEXT,
    role TEXT NOT NULL, sha256 TEXT, PRIMARY KEY (run_id, path, role)
);
CREATE TABLE plan_roots (
    run_id TEXT NOT NULL REFERENCES runs, scope TEXT, region TEXT, host TEXT,
    root_id TEXT, execution_id TEXT, cursor_number INTEGER
);
CREATE TABLE operators (
    run_id TEXT NOT NULL REFERENCES runs, scope TEXT, region TEXT, operator TEXT,
    schema_name TEXT, relation_name TEXT
);
CREATE TABLE fdw_branches (
    run_id TEXT NOT NULL REFERENCES runs, ordinal INTEGER NOT NULL, branch_id TEXT, region TEXT,
    cursor_number INTEGER, remote_sql TEXT, coverage TEXT, PRIMARY KEY (run_id, ordinal)
);
CREATE TABLE campaign_design (
    run_id TEXT PRIMARY KEY REFERENCES runs, panel TEXT, design_role TEXT, comparison_group TEXT,
    diagnostic_question TEXT, sql_file TEXT, regional_inputs TEXT, result_sha256 TEXT, source TEXT
);
CREATE TABLE profiles (corpus TEXT, profile TEXT, description TEXT, settings TEXT, source TEXT,
                       observations_dir TEXT, PRIMARY KEY(corpus, profile));
CREATE TABLE excluded_files (path TEXT PRIMARY KEY, corpus TEXT, case_id TEXT, reason TEXT);
CREATE INDEX runs_corpus ON runs(corpus, profile, phase);
CREATE INDEX runs_family ON runs(family, repetition);
CREATE INDEX runs_sql ON runs(sql_sha256);
CREATE INDEX assets_run ON assets(run_id);
CREATE INDEX plans_run ON plan_roots(run_id);
CREATE INDEX operators_relation ON operators(relation_name, operator);
CREATE INDEX operators_run ON operators(run_id);
CREATE TABLE collections (corpus TEXT PRIMARY KEY, collection TEXT NOT NULL);
CREATE TABLE planned_conditions (
    run_id TEXT PRIMARY KEY REFERENCES runs, state_id TEXT, planned_phase TEXT, repetition TEXT,
    family TEXT, schema_name TEXT, profile TEXT, scale TEXT, settings TEXT, source TEXT NOT NULL
);
CREATE VIEW selection AS
SELECT r.run_id, c.collection, r.corpus, r.case_id, r.phase AS inventory_phase,
       coalesce(p.planned_phase, r.phase) AS phase, coalesce(r.family,p.family) AS family,
       r.question_id, coalesce(r.state_id,p.state_id) AS state_id,
       coalesce(r.repetition,p.repetition) AS repetition, coalesce(r.profile,p.profile) AS profile,
       coalesce(r.schema_name,p.schema_name) AS schema_name, coalesce(r.scale,p.scale) AS scale,
       r.topology, r.observed_regions, r.quality, r.evidence_kind, r.sql_source,
       r.evidence_path, r.evidence_member
FROM runs r JOIN collections c USING(corpus) LEFT JOIN planned_conditions p USING(run_id);
CREATE VIEW corpora AS SELECT collection, corpus, count(*) AS runs,
    count(sql_source) AS with_sql, sum(quality='complete') AS complete,
    sum(quality='partial') AS partial, sum(quality='raw-only') AS raw_only,
    sum(phase='warmup') AS warmups, sum(phase='retry') AS retries
    FROM selection GROUP BY collection,corpus;
