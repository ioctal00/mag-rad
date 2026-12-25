-- psql, prazna tabela events. Za EU koristiti paritet 0, za US 1.
-- Obim je broj događaja u oba regiona zajedno.
INSERT INTO h1_main_8fe97c2d7f.events SELECT i,i%97+1,i%10000+1,i%8,(i%97)::numeric(12,2),md5(i::text)
FROM generate_series(1,:obim) i WHERE ((i-1)/1000)%2=:paritet;
ANALYZE h1_main_8fe97c2d7f.events;
