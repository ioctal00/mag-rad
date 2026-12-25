-- Koliki je iznos obrađenih reklamacija po sedmici otpreme?
SELECT s.dispatch_day / 7 AS k, c.cents::bigint AS v
FROM shipments s JOIN claims c USING (shipment_id)
