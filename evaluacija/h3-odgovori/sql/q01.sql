-- Kolika je ukupna masa otpremljena po danu otpreme?
SELECT dispatch_day AS k, grams::bigint AS v FROM shipments
