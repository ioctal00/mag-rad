-- psql: -v n=125000 -v region=0 -v citus=on (EU=0, US=1).
-- n is the global shipment count. A fresh database is required per scale.
\set ON_ERROR_STOP on
BEGIN;
CREATE SCHEMA freight_v1;
SET LOCAL search_path = freight_v1, public;
CREATE TABLE shipments (
    shipment_id bigint PRIMARY KEY, carrier integer NOT NULL, depot integer NOT NULL,
    dispatch_day integer NOT NULL, promised_hours integer NOT NULL, grams integer NOT NULL
);
CREATE TABLE scans (
    shipment_id bigint NOT NULL, step integer NOT NULL, elapsed_hours integer NOT NULL,
    station integer NOT NULL, PRIMARY KEY (shipment_id, step)
);
CREATE TABLE claims (
    shipment_id bigint NOT NULL, reason integer NOT NULL, cents integer NOT NULL,
    PRIMARY KEY (shipment_id, reason)
);
CREATE TABLE tariffs (depot integer PRIMARY KEY, zone integer NOT NULL, rate integer NOT NULL);
\if :citus
SET LOCAL citus.shard_count = 16;
SELECT create_distributed_table('shipments','shipment_id',colocate_with=>'none');
SELECT create_distributed_table('scans','shipment_id',colocate_with=>'shipments');
SELECT create_distributed_table('claims','shipment_id',colocate_with=>'shipments');
SELECT create_reference_table('tariffs');
\endif
INSERT INTO tariffs SELECT d, d % 9, 3 + d % 17 FROM generate_series(0,180) d;
INSERT INTO shipments
SELECT i, (i / 7) % 29, (i / 11) % 181, (i / 53) % 91,
       8 + (i / 13) % 56, 100 + (i * 7919::bigint) % 25000
FROM generate_series(1, :n) i WHERE i % 2 = :region;
INSERT INTO scans
SELECT s.shipment_id, t, t * (2 + s.shipment_id % 11) + (s.shipment_id / 19) % 7,
       (s.depot + t * (1 + s.carrier % 5)) % 181
FROM shipments s CROSS JOIN generate_series(1,5) t
WHERE t <= 2 + (s.shipment_id / 2) % 4;
INSERT INTO claims
SELECT shipment_id, 1, 30 + grams / 5 FROM shipments WHERE shipment_id % 7 = 0
UNION ALL
SELECT shipment_id, 2, 100 + grams / 8 FROM shipments WHERE shipment_id % 19 = 0;
ANALYZE shipments;
ANALYZE scans;
ANALYZE claims;
ANALYZE tariffs;
COMMIT;
