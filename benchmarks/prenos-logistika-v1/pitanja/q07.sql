-- Koliko sati kasne pošiljke pri posljednjem skeniranju, zbirno po prevozniku?
WITH last_scan AS (
    SELECT shipment_id, max(elapsed_hours) AS last_hour FROM scans GROUP BY shipment_id
)
SELECT carrier AS k, greatest(last_hour - promised_hours, 0)::bigint AS v
FROM shipments JOIN last_scan USING (shipment_id)
