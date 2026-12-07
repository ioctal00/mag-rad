-- Kolika je masa po terminalu za pošiljke bez ijedne reklamacije?
SELECT s.depot AS k, s.grams::bigint AS v FROM shipments s
WHERE NOT EXISTS (SELECT 1 FROM claims c WHERE c.shipment_id = s.shipment_id)
