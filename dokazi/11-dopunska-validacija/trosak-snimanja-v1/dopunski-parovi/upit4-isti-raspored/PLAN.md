# Upit 4: isti Citusov raspored bez Citracera (plan, zapisan prije mjerenja)

**Zašto.** U [prethodnom mjerenju](../upit4-dva-jezgra/PLAN.md) način „istovremeno" ubrzava i pripremnu fazu, a snimanje ne. Zato ne razdvaja tačno dobit i trošak snimanja.

Ista ćelija, isti upit, 12 blokova po tri načina, svaki od šest redoslijeda dvaput, jedan blok zagrijavanja:

1. **Obično**: bez snimanja.
2. **Raspored kao pri snimanju**: bez Citracera. Na koordinatoru se samo uključi brojanje redova (`auto_explain`, bez mjerenja vremena, s pragom od oko 23 dana, pa ništa ne zapisuje). Citus to tumači isto kao snimanje i koristi isti način izvršavanja.
3. **Sa snimanjem**.

- **2 − 1**: šta donosi sam promijenjeni Citusov način rada, zajedno s njegovim dodatnim poslom.
- **3 − 2**: trošak samog Citracera.
- **3 − 1**: ono što korisnik vidi.

Pravila su ista: razlika je jasna kad ima isti predznak u najmanje 10 od 12 blokova, ništa se ne izbacuje, CPU se bilježi svake sekunde. Proba prije mjerenja mora pokazati isti raspored zadataka na koordinatoru u načinima 2 i 3. Ako ne pokaže, mjerenje se ne izvodi.
