-- Koliki je iznos reklamacija po terminalu za pošiljke s oba razloga reklamacije?
WITH disputed AS (
    SELECT shipment_id, sum(cents) AS amount FROM claims
    GROUP BY shipment_id HAVING count(*) = 2
)
SELECT depot AS k, amount AS v FROM shipments JOIN disputed USING (shipment_id)
