-- Koliki je sedmični zbir dnevnih maksimuma broja skeniranja na jednoj stanici svakog regiona?
WITH daily AS (
    SELECT s.dispatch_day, e.station, count(*) AS hits
    FROM shipments s JOIN scans e USING (shipment_id)
    GROUP BY s.dispatch_day, e.station
), peaks AS (
    SELECT dispatch_day, max(hits) AS peak FROM daily GROUP BY dispatch_day
)
SELECT dispatch_day / 7 AS k, peak AS v FROM peaks
