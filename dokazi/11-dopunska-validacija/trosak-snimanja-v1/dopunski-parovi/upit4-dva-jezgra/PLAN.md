# Upit 4 na dva jezgra: plan, zapisan prije mjerenja

**Pitanje.** Zašto je upit 4 na dva jezgra nekad brži sa snimanjem?

**Pretpostavka.** Bez snimanja EU koordinator svoja četiri zadatka spajanja izvršava tek poslije zadataka radnika, jedan za drugim. Sa snimanjem Citus svih 12 zadataka izvršava istovremeno. To štedi vrijeme i pokriva dio troška snimanja.

## Tri načina

1. **Obično**: bez snimanja, zatečene postavke.
2. **Istovremeno**: bez snimanja, uz `citus.enable_local_execution = off` na EU koordinatoru. Citus tada i lokalne zadatke šalje preko zasebnih veza.
3. **Sa snimanjem**: zatečene postavke.

Isti upit, isti podaci, ista ćelija (2 vCPU po čvoru). Jedan blok sadrži sva tri načina, jedan za drugim. Blokova je 12: svaki od šest mogućih redoslijeda dvaput. Prije njih ide jedan blok zagrijavanja koji se ne računa. Pauza prije svakog izvršenja je 2 s.

## Šta se bilježi

- Trajanje upita, isti sat kao u glavnom ogledu.
- Na GAC-u i tri EU čvora, svake sekunde: utrošeni CPU (ukupno, PostgreSQL i agent zasebno), oduzeti CPU (steal), čekanje na disk. Bilježi se jednako u sva tri načina.

## Kako se čita

- **2 − 1** je učinak istovremenog rada. Ako je negativan u većini blokova i medijan mu je jasno ispod nule, stvarno ubrzanje postoji.
- **3 − 2** je trošak snimanja kada je raspored zadataka isti.
- **3 − 1** je ono što korisnik vidi.
- **Utrošeni CPU** pokazuje da li snimanje dodaje posao i kada se trajanje ne poveća.
- Ako 2 − 1 nije jasno ispod nule, pretpostavka o uštedi nije potvrđena, i to će tako biti zapisano.

Za svaku razliku navode se medijan, najmanja i najveća vrijednost i broj blokova s istim predznakom. Razlika je jasna ako ima isti predznak u najmanje 10 od 12 blokova (dvostrani test znaka, p < 0,04). Nijedno ispravno izvršenje se ne izbacuje. Neispravan blok se ponavlja jednom, cijeli.

Zasebnom probom, izvan mjerenja, provjerava se da način 2 zaista mijenja raspored: broji se koliko procesa spajanja istovremeno radi na koordinatoru u svakom načinu.
