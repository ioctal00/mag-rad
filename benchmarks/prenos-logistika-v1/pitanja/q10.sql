-- Kolika je ukupna masa deset najtežih pošiljki po terminalu iz svakog regiona?
WITH ranked AS (
    SELECT depot, grams, row_number() OVER
        (PARTITION BY depot ORDER BY grams DESC, shipment_id) AS ranking FROM shipments
)
SELECT depot AS k, grams::bigint AS v FROM ranked WHERE ranking <= 10
