# Referentni režimi: rezultati H2 i H3

**Izvršeno je svih 240 planiranih stanja, jednom po stanju. Svi SQL
rezultati su potpuno pročitani i svih 240 skupova izvora je provjereno.**
Ovaj test ne mijenja ranije zaključane rezultate niti rukopis.

## Šta smo ispitali

Četiri SQL porodice daju H2 reference i neviđene kombinacije; četiri
druge porodice ispituju prenos zamrznutog modela u H3. Koristi se jedna
EU regionalna putanja s dva workera. Obim je 100.000, 400.000, 1,6 miliona
i 6,4 miliona događaja, uz iste dimenzijske tabele i sadržajno provjerene
zajedničke događaje. Mijenjani su raspored rada 50/50, 70/30 i 90/10,
worker memorija 64 KiB/16 MiB, regionalna memorija 64 KiB/256 MiB te
dodatno WAN kašnjenje 0/40/80 ms. To nije puni kartezijanski proizvod:
obim i WAN su odvojene H3 kontrole, a 70/30 dodatna large kontrola.

Ulaz su tri kontinuirane koordinate:

$$x=(ISF,T_w/W,T_r/W).$$

`W` su osnovne worker emisije; `Tw` worker temp upis; `Tr` temp upis
regionalnog korijenskog backenda. To nisu tri binarne zastavice, niti
procjena CPU-a, RAM-a ili uzroka sporosti. Opažene oznake su zasebno:
A ako je ISF>0,20, B ako je Tw>0, C ako je Tr>0; 0 označava odsustvo
sve tri pojave u tim opsezima.

FCM i K-means imaju četiri centra, učena samo iz potvrđenih čistih
referenci. H2 izostavlja cijelu SQL porodicu; H3 ne uči ponovo. Provjera
pita jesu li prisutne pojave rangirane ispred odsutnih. `S=1` znači da
jesu u svim poređenjima, vezani rang daje 0,5, pogrešan 0. Rezultat se
ujednačeno sažima po opaženoj kombinaciji i porodici. **S nije procenat
tačno klasifikovanih SQL izvršenja.**

## H2: prednost nije potvrđena

Od 32 stanja, 27 ima potpun ulaz. Pet Q06 stanja nema primjenjiv ISF:
worker planovi ne daju sve potrebne uporedive grupe. Tragovi su potpuni.
U dva od četiri izostavljanja porodice K-means ne daje jednoznačno
mapiranje regionalne reference na centar. Slabija C referenca završava
uz osnovnu, pa nastaje podjela 50/50. Zaključani postupak to ne razrješava
proizvoljnom oznakom. **Puno H2 poređenje zato ima status nepotpunog testa,
a ne dokaza nadmoći jednog algoritma.**

Na dva važeća prolaza, ukupno 11 stanja, rezultat je:

| Opis | S ukupno | S za mješovite slučajeve |
|---|---:|---:|
| Puno FCM članstvo | 0,91146 | 0,72917 |
| Dominantni FCM centar | 0,89063 | 0,72917 |
| Tvrdi K-means | 0,89063 | 0,72917 |
| Sve K-means udaljenosti | 0,91146 | 0,72917 |

Mješoviti slučajevi u ovoj djelimičnoj usporedbi dolaze iz **jedne**
porodice, Q09. Ne predstavljaju sve tri porodice koje su proizvele
mješovite pojave. Nisu zadovoljeni uslovi za potvrdu H2: svi prolazi
moraju biti važeći, S za čiste/dvostruke/trostruke slučajeve najmanje
0,90, a prednost na mješovitima najmanje 0,05 nad oba tvrda opisa,
uz propisani smjer po porodicama. Čak ni na važećem dijelu mješovitog
podskupa prednost punog članstva nije opažena.

Završno učenje na svim 14 potvrđenih čistih referenci daje važeće
mapirane modele. Prema unaprijed zadanom PLAN-u to dozvoljava **H3
provjeru tog završnog modela**, ne pretvara H2 u uspješan test.

## H3: stabilan dio opisa, ali nepotpuna zbirna potvrda

H3 ima 208 uspješnih snimaka i 206 podobnih putanja. Dvije Q21 putanje,
po jedna na small i medium obimu, nemaju ISF zbog razlike worker planova.
Njihov rad je zabilježen i pripisan; nepoznato nije zamijenjeno nulom.

| Kontrola | S punog FCM-a | Potpuni uporedivi parovi |
|---|---:|---|
| 100.000 događaja | 1,00000 | Ne: 31/32 |
| 400.000 događaja | 0,96354 | Ne: 31/32 |
| 1,6 miliona događaja | 0,96354 | Da: 32/32 |
| 6,4 miliona događaja | 0,92708 | Da: 32/32 |
| WAN 0/40/80 ms | 0,96354 na svakom nivou | Da |
| Raspored 50/50, 70/30, 90/10 | 0,96354 na svakom nivou | Da |

Brojčani kriterij je S≥0,90 i pad prema odgovarajućoj referenci ≤0,05,
uz unaprijed traženu pokrivenost. Najveći pad je 0,03646 na xlarge.
Svi dostupni nivoi prolaze brojčani dio, ali **zbirna H3 odluka ostaje
nepotpuna zbog dva nedostajuća uparena ulaza**. To nije neuspjeh SQL-a
niti dokaz da je cijeli prenos potvrđen.

Ukupni S na podobnom dijelu je 0,96329 za puno članstvo, 0,94878 za
tvrdi FCM/K-means i 0,96503 za sve K-means udaljenosti. Nije pokazana
posebna prednost fuzzy normalizacije nad čuvanjem svih udaljenosti.
WAN intervencija je ostvarena: medijani opaženog TCP povezivanja su
približno 0,29/40,51/80,52 ms. Stabilnost izlaza modela koji ne sadrži
vrijeme **nije detekcija mrežnog problema**.

## Najvažnije fizičko objašnjenje

Kod Q05, u stanju samo s regionalnim upisom, ista pojava ostaje prisutna:

| Obim | Regionalni upis, B | Tr/W, B/emisiji | FCM članstvo C |
|---|---:|---:|---:|
| small | 5.554.176 | 28,223 | 0,677 |
| medium | 5.693.440 | 11,686 | 0,372 |
| large | 5.734.400 | 3,479 | 0,103 |
| xlarge | 5.898.240 | 0,937 | 0,011 |

Na xlarge osnovna referenca dobija članstvo 0,966, iako je C prisutan.
Omjer ispravno opisuje manje upisa po worker emisiji; članstvo ispravno
izražava geometrijsku blizinu tom prototipu. **Iz toga ipak ne slijedi
odsustvo regionalne materijalizacije.** Ovo objašnjava granicu izabranog
zadatka, ne dokazuje matematičku neispravnost FCM-a.

Visok zbirni S također ne znači jednaku uspješnost za sve kombinacije:
potpuno opaženi mješoviti H3 slučajevi u modelskom računu dolaze samo iz
Q05. Njihov S je 0,80357 za puno članstvo/sve KM udaljenosti, a 0,72917
za tvrde opise. Stalni komparator koji uvijek daje prednost A/B/C nad
osnovnom referencom ovdje ima 0,81250, ali ukupno samo 0,41406: dobar
rezultat isključivo na mješovitima nije dovoljan za cijeli zadatak.
U tri druge porodice ovaj ulaz uglavnom razlikuje samo
osnovni slučaj od koncentracije rada. **Kod Q22 je u 30 od 52 stanja
zabilježen upis zasebnih koordinatorskih zadataka uz Tr=0.** Taj rad
postoji u tragovima, ali nije u zaključanoj korijenskoj Tr koordinati.

## Zaključak i stanje infrastrukture

Kampanja daje konkretne dokaze da **prototipska sličnost, prisustvo pojave
i potpun fizički opis nisu isto**. H2 nije potvrđena ovim protokolom;
H3 daje dobre uslovne rangove, ali ne i potpunu zbirnu potvrdu. Raniji
pozitivni i negativni testovi ostaju netaknuti. Nema osnove za tvrdnju
da je svako grupisanje pogrešno, niti za naknadno popravljanje praga
ili izostavljanje nepodobnih stanja bez objašnjenja.

Memorijske postavke, WAN, raspored shardova i privremeni režim
controllera su vraćeni. Xlarge sintetički dataset ostaje učitan;
privatni backup prethodnih podataka je sačuvan. Nema novih SQL run-ova
u analizi, ponovnog učenja H3, promjene formula ili izmjene rukopisa.


# Reference Mixture: Navigacija

- [Capture indeks: svih 240 stanja](capture-index.csv)
- [H2 rezultat](h2/result.json) i [freeze](h2/frozen.json)
- [H3 izvještaj](h3/README.md)
- [Dataset dokazi](technical/datasets/)
- [Provjera izvora](technical/source/source_report.json)
- [Identity receipt](technical/identity/receipt.json)
- [Kontrolne sume izvora i izlaza](manifest.json)

Trace, request i SQL linkovi vode do originala; sačuvati relativni raspored direktorija.
Physical-check linkovi vode do ispravljenih gzip kopija.
Manifest ne uključuje vlastitu kontrolnu sumu. Nema ponovne evaluacije; generator ne dodaje zaključke.
