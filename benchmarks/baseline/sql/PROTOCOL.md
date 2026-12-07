# Trošak prema osnovi bez dodatne dijagnostike

Ovo je novo mjerenje. Stari rezultati i prekinuta repartition proba ostaju
sačuvani. H1–H4 se ne ponavljaju.

## Tri uslova

| Uslov | PostgreSQL procesi | Izvršavanje upita |
| --- | --- | --- |
| `clean` | Bez učitanih `citracer_pg`, `pg_stat_statements` i `auto_explain` | Obični SQL, bez EXPLAIN-a i snimanja |
| `idle` | Izvorna dijagnostička instalacija, uključujući regionalni `auto_explain` | Citracer ne snima upit |
| `full` | Ista instalacija kao `idle` | Potpuno Citracer snimanje |

Citus i postgres_fdw ostaju dio izvršnog mehanizma, a standardni PostgreSQL
brojači nisu uklonjeni iz izvornog koda. Zato je `clean` operativno baza bez
**dodatne dijagnostike**, ne druga implementacija baze. Čisto stanje se
postiže restartom PostgreSQL-a, ne samo zastavicom `enabled=off`.
Provjeravaju se efektivne postavke i mape učitanih biblioteka u novim
backendima svakog čvora. Servisi Citracer agenta i kontrolera su zaustavljeni.

## Fiksirani postupak

- Četiri postojeća SQL oblika: regionalni count pushdown, FDW tok iz tri
  regiona, GAC finalizacija i nekolocirani JOIN s repartition razmjenom.
  Koriste se neizmijenjeni SQL-ovi prethodnog overhead panela.
- Pet makroblokova. U svakom se po jednom primjenjuju čista i izvorna
  konfiguracija, u unaprijed nasumično određenom redoslijedu. Čista faza
  ide prva u tri bloka, a učitana u dva bloka.
- U svakoj konfiguraciji i za svaki upit jedno zagrijavanje po uslovu,
  zatim dva mjerena izvršenja. Ukupno deset mjerenja po upitu i uslovu.
  `idle` i `full` se unutar izvornog stanja dodatno nasumično raspoređuju.
- To daje 120 mjerenih SQL izvršenja i 60 zagrijavanja. Deset opažanja
  pripada pet restartnih blokova, nisu deset nezavisnih restartnih replika.
- Podaci, WAN, SQL, shardovi, FDW opcije i memorija upita ne mijenjaju se
  između uslova. Pomoćni JOIN pogled privremeno se vraća samo ako nedostaje.
- Primarna granica vremena je životni vijek `psql` procesa, s potpunim
  čitanjem identičnog CSV rezultata. Priprema, restart, zagrijavanje,
  preuzimanje i rekonstrukcija traga nisu uključeni.
- Bilježe se oba medijana i njihova razlika, razlike uparenih opažanja,
  raspon i medijanska apsolutna odstupanja. Negativne razlike se ne uklanjaju.
  Dodatno se prikazuju razlike medijana unutar pet makroblokova.
- `full-clean` mjeri ukupan dodatak zatečenog dijagnostičkog paketa.
  `full-idle` mjeri dodatak aktivacije Citracera uz zajedničku dijagnostiku.
  Prvi kontrast nije izolovana cijena samo Citracer koda.

## Uslovi prihvatanja

Potpuna potrošnja i jednak hash rezultata, potpuni tragovi bez gubitka,
isti kod i podaci prije i poslije te dokaz repartition mehanizma u stvarnim
tragovima. Timeout je 120 s po upitu, a ukupni limit dva sata.

Guard prati OOM, dostupnu memoriju, disk i spool writer. Memorijski PSI
ocjenjuje se preko cijele konfiguracijske faze od najmanje deset sekundi,
uz granice 5% `some` i 2% `full`. Ne ocjenjuje se kratka pauza između dva
SSH poziva. Ovaj vremenski opseg propisan je prije novog mjerenja i ne
mijenja status starog zaustavljenog pokušaja. Svi resursni uzorci se čuvaju.

Nema selektivnog ponavljanja neuspjelih mjerenja. Poslije svakog neuspjeha
prvo se vraćaju postavke i servisi. Novi pokušaj mora biti zaseban paket.

## Dokazi

Runner: `run.py`. Sirovi paketi su u
`master-regimes-infra/generated/final-evidence/collector-clean-baseline-v1/`.
Objavljeni sažetak ne sadrži tajne, sadržaj rezultata upita ni nove hipoteze.
