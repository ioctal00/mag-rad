-- Kolika je ukupna masa po prevozniku iznad prosjeka njegovog regionalnog terminala?
WITH peer AS (
    SELECT carrier, grams, avg(grams) OVER (PARTITION BY depot) AS depot_avg FROM shipments
)
SELECT carrier AS k, grams::bigint AS v FROM peer WHERE grams > depot_avg
