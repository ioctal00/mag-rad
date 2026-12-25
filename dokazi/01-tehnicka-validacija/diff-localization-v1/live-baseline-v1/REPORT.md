# Da li diff pokazuje pravo mjesto promjene?

**Offline rezultat:** postojeći diff tačno prikazuje provjerene temp promjene
na nivou worker zbira i regionalne SQL naredbe. Ne daje opće uparivanje
pojedinačnih worker SQL naredbi. To su različite rezolucije, ne jedna
zbirna ocjena alata.

## Šta je provjereno

Uzeli smo već snimljene lokalne SQL planove i zasebno pročitali korijenski
brojač `Temp Written Blocks`. Za poznatu veličinu bloka račun je:

\[
T(s)=\text{broj blokova}(s)\cdot\text{veličina bloka},\qquad
\Delta(s)=T_{\mathrm{poslije}}(s)-T_{\mathrm{prije}}(s).
\]

Zatim smo provjerili da li postojeći Citracerov diff daje isto mjesto,
vrijednosti prije i poslije i razliku. Referentni čitač ne poziva kod
obračuna ili diffa. Referenca i protokol sačuvani su prije bodovanja.
Ipak, ovo je naknadna provjera postojećih podataka, a oba postupka koriste
iste snimljene događaje. Nije nezavisno mjerenje cijele instrumentacije.

Temp je kumulativni upis, ne vršna memorija ili dokaz uzroka sporosti.
Korijen nije sabran sa svojim operatorima. Worker zbir prihvaćen je samo
za pripisane, nepoklopljene lokalne SQL korijene. Nepoznat brojač ili
nejasna pripadnost nisu pretvoreni u nulu.

## Zašto ovaj skup

Širu osnovu čini **240 postojećih stanja iz osam SQL porodica**, s potpunim
sirovim izvorima. Među njima je 360 konfiguracijski uparenih poređenja
memorijskih uslova uz iste ostale oznake dizajna. Nije pokrenut novi SQL
niti su slučajevi birani prema uspješnosti diffa. Svi ti parovi imaju
jednak sačuvani potpis potpuno potrošenog rezultata.

Uključeni su agregacija, analitika po korisniku, detaljno spajanje,
potpuno uređivanje, provjera postojanja, uređena statistika, spajanje s
izvedenom stranom i lokalno koordinatorsko spajanje. Promjene worker
zbira postoje u šest porodica, regionalnog korijena u četiri. Ostale
poznate vrijednosti ostaju kontrola bez promjene, ne nestaju iz analize.

Pregledani su i svi tragovi glavnog korpusa, uključujući 126 intervencija
i 500 parova ponovljenih stanja. Gotovih 1.000 tragova postoji, ali su
sirovi izvori na provjerenim lokacijama dostupni samo za četiri snimka.
Oni daju još dva para ponavljanja i šest provjerljivih regionalnih
vrijednosti bez promjene. Worker pripadnost tih izvora ostaje nepotpuna.
Preostalih 750 planiranih poređenja snimaka glavnog korpusa nema potrebnu
sirovu referencu i nisu uračunata kao uspjeh.

Broj parova i broj lokalnih promjena **nisu broj nezavisnih eksperimenata**.
Isto stanje ulazi u više kontrasta, a pojedinačna naredba i njen worker
zbir predstavljaju isti rad na različitim nivoima. Te redove ne sabiramo.

## Rezultat

| Rezolucija | Poznate promjene | Tačno mjesto i iznos | Nerazriješene promjene | Poznate vrijednosti bez promjene |
| --- | ---: | ---: | ---: | ---: |
| Zbir po workeru | 174 | 174 | 0 | 546, sve tačno |
| Regionalna SQL naredba | 76 | 76 | 0 | 290, sve tačno |
| Pojedinačna worker SQL naredba | 2.689 | 0 | 2.689 | 11.327, taj nivo nije prikazan |

Na podržanim nivoima nije ostala pogrešna brojčana razlika, propuštena
promjena ili dodatna tvrdnja bez potpore u potpunoj referenci. Osam
worker tvrdnji na nepotpunim starim izvorima ostaje neprovjerljivo.
Neprovjerljivo nije isto što i pogrešno, ali nije ni tačno potvrđeno.

Najvažnija granica je treći red. Tačan worker zbir ne znači da je diff
imenovao baš onu SQL naredbu koja se promijenila. Referenca poznaje
te naredbe, ali trenutni izlaz diffa nema takvo opće uparivanje. Novi
snimci sami po sebi ne mogu ukloniti tu implementacijsku granicu.

## Stvarni primjer

Isti upit s potpunim uređivanjem rezultata ima jednake rezultate u dva
memorijska uslova. Sačuvani par je `h2:S0031` prema `h2:S0030` u postojećoj
referentnoj kampanji. GAC prima regionalni rezultat preko FDW-a.

| Mjesto i opseg | Prije, B | Poslije, B |
| --- | ---: | ---: |
| EU worker 1, zbir pripisanih korijena | 226.426.880 | 0 |
| EU worker 2, zbir pripisanih korijena | 24.453.120 | 0 |
| EU koordinator, regionalni korijen | 0 | 603.668.480 |

Diff pravilno pokazuje nestanak upisa na workerima i pojavu na
regionalnom korijenu. **Nije dobijen jednak ukupni upis** i primjer se
ne predstavlja kao takva kolizija. Nije ni dokaz premještanja iste
datoteke, ukupnog troška ili automatske dijagnoze uzroka sporosti.

## Šta još nije izvršeno

U postojećim kontrolisanim parovima nije nađeno premještanje upisa sa
jednog workera na drugi uz isti SQL i podatke. Zato je pripremljen
uslovni pilot od najviše osam snimaka, a tek nakon njegovog uspjeha
panel od 40 snimaka. To bi bilo osam stanja s pet ponavljanja, ne 40
različitih scenarija. Read-only preflight je prošao. Start čeka potvrdu
autora i nije dio rezultata iz gornje tabele.

Ovaj nalaz ne mijenja H2/H3. Potvrđuje provjerenu lokalizaciju na
podržanim nivoima, uz izričito neprihvaćenu finiju rezoluciju. Ne dokazuje
prenosivost na proizvoljnu topologiju niti bržu dijagnozu DBA korisnika.

## Dokazi i reprodukcija

Korijen paketa je
`master-regimes-infra/generated/final-evidence/diff-localization-v1/`.

| Tražim | Putanja unutar paketa |
| --- | --- |
| Snimke, izvore i sve razloge nedostupnosti | `inventory/captures.jsonl`, `inventory/pair-manifest.jsonl` |
| Referencu sačuvanu prije bodovanja | `reference-v6/reference-lock.json`, `references.jsonl.gz` u istom direktoriju |
| Konačnu offline ocjenu | `baseline-v3/summary.json`, `pair-results.json`, `manifest.json` |
| Izvorne primjere odabrane prije bodovanja | `source-inspection-v1.json` |
| Provjeru primjera neposredno u raw planovima i brojke dijagrama | `report-v2/source-spot-check.json`, `figure-example.json` u istom direktoriju |
| Neizvršeni živi panel | `live-panel/plan.json`, `preflight.json` |

[README](README.md) daje komande. Verzija produkcijskog koda je
`8947522d24bdb413740d2a183db90cdd152580ab`, a kontrolne sume stvarno
korištenih datoteka čuva `evaluation-lock.json`. Kod produkcijskog
obračuna, diffa i kolektora nije mijenjan.

Razvojne reference v1–v5 ostaju sačuvane, ali nisu rezultati bodovanja.
Prvi prolaz `baseline-v1` otkrio je grešku evaluacijskog adaptera:
različit tekstualni zapis istog backend timestamp-a nije bio prepoznat
kao isti identitet. Zasebna provjera izvora i regresijski test opravdali
su tačno decimalno poređenje, bez vremenske tolerancije. `baseline-v2`
otklanja taj problem. `baseline-v3` dodatno čuva nepoznat identitet kao
neprovjerljiv umjesto da ga proglasi dodatnom pogrešnom tvrdnjom.
Sažeci v2 i v3 su jednaki. Prvobitni izlazi nisu obrisani niti su njihove
adapter greške proglašene greškama Citracera.
