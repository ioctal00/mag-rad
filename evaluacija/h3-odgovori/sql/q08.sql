-- Koliko uzastopnih obilazaka traje više od osam sati po dolaznoj stanici?
WITH gaps AS (
    SELECT station, elapsed_hours - lag(elapsed_hours) OVER
        (PARTITION BY shipment_id ORDER BY step) AS hours_between FROM scans
)
SELECT station AS k, 1::bigint AS v FROM gaps WHERE hours_between > 8
