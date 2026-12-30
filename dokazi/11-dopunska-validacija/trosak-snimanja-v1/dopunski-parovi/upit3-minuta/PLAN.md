# Upit 3 i puna minuta: plan, zapisan prije mjerenja

Osnovni klaster, samo **bez snimanja**, bez ijedne promjene postavki. Upit 3 izvršava se 40 puta, naizmjenično s početkom oko :27 i oko :57 u minuti.
Izvršenja od :57 prelaze punu minutu, ona od :27 su kontrola. Na GAC-u se svake 0,2 s bilježe CPU, steal i CPU PostgreSQL-a.

- Ako su duga izvršenja (više od 1 s iznad medijana kontrole) češća kod :57, skokovi u glavnom ogledu ne zavise od snimanja, nego od trenutka početka.
- Ako uz skok raste steal, CPU je oduzeo host. Ako utrošeni CPU raste bez steala, procesor je isti posao radio sporije. Ako CPU stoji, čekalo se na nešto drugo.
- Ako skokova nema, uzrok tri skoka ostaje najvjerovatniji, ne dokazan.
