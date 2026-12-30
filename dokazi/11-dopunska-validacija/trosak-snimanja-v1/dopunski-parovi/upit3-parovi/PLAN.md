# Upit 3: trošak snimanja bez smetnje oko pune minute (plan, zapisan prije mjerenja)

Osnovni klaster, iste postavke kao u uslovu A (regionalni `auto_explain` privremeno isključen). 20 parova i jedan za zagrijavanje.
Oba izvršenja para su u istoj minuti: prvo počinje oko :12, drugo oko :42, pa nijedno ne prelazi punu minutu. Redoslijed se mijenja naizmjenično.
Bilježi se trajanje, isti sat kao u glavnom ogledu, i CPU koji je PostgreSQL na GAC-u potrošio tokom upita.

Razlika je jasna ako ima isti predznak u najmanje 15 od 20 parova (dvostrani test znaka, p < 0,05). Navode se medijan, raspon i 95% interval prosječne razlike.
Ništa se ne izbacuje. Glavna tabela ogleda se ne mijenja; ovo je zasebna dopunska provjera.
