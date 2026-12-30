-- Koliko pošiljki po zoni ima petu kontrolnu tačku, ali nema reklamaciju za razlog 1?
SELECT t.zone AS k, 1::bigint AS v FROM shipments s JOIN tariffs t USING (depot)
WHERE EXISTS (SELECT 1 FROM scans e WHERE e.shipment_id=s.shipment_id AND e.step=5)
  AND NOT EXISTS (SELECT 1 FROM claims c WHERE c.shipment_id=s.shipment_id AND c.reason=1)
