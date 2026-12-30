-- GAC s već podešenim vezama na regionalne koordinatore.

CREATE SCHEMA IF NOT EXISTS fdw_eu;
CREATE FOREIGN TABLE IF NOT EXISTS fdw_eu.mr_joined_events_repartition (
    event_id bigint, tenant_id bigint, user_id bigint,
    value double precision, created_at timestamptz,
    user_segment text, user_status text
) SERVER eu_citus OPTIONS (
    schema_name 'public', table_name 'mr_joined_events_repartition',
    fetch_size '1000', async_capable 'false'
);

CREATE SCHEMA IF NOT EXISTS fdw_us;
CREATE FOREIGN TABLE IF NOT EXISTS fdw_us.mr_joined_events_repartition (
    event_id bigint, tenant_id bigint, user_id bigint,
    value double precision, created_at timestamptz,
    user_segment text, user_status text
) SERVER us_citus OPTIONS (
    schema_name 'public', table_name 'mr_joined_events_repartition',
    fetch_size '1000', async_capable 'false'
);

CREATE SCHEMA IF NOT EXISTS fdw_apac;
CREATE FOREIGN TABLE IF NOT EXISTS fdw_apac.mr_joined_events_repartition (
    event_id bigint, tenant_id bigint, user_id bigint,
    value double precision, created_at timestamptz,
    user_segment text, user_status text
) SERVER apac_citus OPTIONS (
    schema_name 'public', table_name 'mr_joined_events_repartition',
    fetch_size '1000', async_capable 'false'
);
