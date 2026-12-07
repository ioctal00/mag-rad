-- Koliki je obračun prevoza po tarifnoj zoni za pošiljke teže od 10 kg?
SELECT t.zone AS k, s.grams::bigint * t.rate AS v
FROM shipments s JOIN tariffs t USING (depot) WHERE s.grams > 10000
