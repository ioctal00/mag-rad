-- Koliko je kontrolnih skeniranja već bilo izvan obećanog roka po prevozniku?
SELECT s.carrier AS k, 1::bigint AS v FROM shipments s JOIN scans e USING (shipment_id)
WHERE e.elapsed_hours > s.promised_hours
