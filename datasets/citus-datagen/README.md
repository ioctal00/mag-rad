# `citus-datagen`

Deterministički generator podataka za sintetičku regionalnu Citus shemu (`tenants`, `events`, `users`, `global_users`) korištenu u magistarskom radu. Alat ima jasno ograničenu namjenu: umjesto opšteg okvira za generisanje podataka, stvara ponovljive regionalne skupove podataka za eksperimentalno opterećenje i analizu planova izvršenja u distribuiranom PostgreSQL i Citus okruženju.

## Trenutno stanje i obuhvat

Direktorij sadrži radni komandni interfejs i prateće resurse za pripremu pojedinačnog regiona i višeregionalnih postavki s globalnim analitičkim čvorom (GAC).

Implementirane komponente:

- ulazna tačka komandnog interfejsa `main.py` s naredbama `generate`, `load` i `reset-and-load`
- učitavanje postavki iz okruženja i datoteka `.env.development` i `.env`
- generisanje CSV datoteka `tenants.csv`, `users.csv`, opcionalno `global_users.csv` i `events.csv`
- inicijalizacija sheme putem [`sql/minimal_schema.sql`](sql/minimal_schema.sql)
- učitavanje u PostgreSQL putem `psql` i naredbe `\copy`
- C++ generator `copy_pipe` u [`tools/cpp/`](tools/cpp/README.md) za direktno slanje redova u `\copy`
- pomoćne skripte `./bin/load` i `./bin/reset-and-load`
- udaljeno postavljanje i podešavanje okruženja putem Ansible postavki u [`../../infra/`](../../infra/README.md)
- dodjela raspona tenanata po regionima putem generisane konfiguracije infrastrukture
- opcionalno opterećenje nekolociranog spajanja kroz tabelu `global_users` (koju koriste regionalni pogledi poput `mr_joined_events_repartition`, dokumentovani u [katalogu SQL upita](../../benchmarks/KATALOG-UPITA.md))

## Ciljna baza i tok izvršavanja

Generator je namijenjen bazi koju priprema infrastruktura u [`../../infra/`](../../infra/README.md):

- baza podataka: `app`
- PostgreSQL superkorisnik: `postgres`
- aplikacijski korisnik: `app`
- direktni PostgreSQL port: `5432`
- PgBouncer port: `6432`

Za eksperimentalna pokretanja na klasteru generator se postavlja na regionalni Citus koordinator, izvršava lokalno na tom čvoru za zadani regionalni raspon tenanata, stvara CSV pakete ili direktno prosleđuje redove putem `copy_pipe` te učitava podatke lokalnom naredbom `psql`. Takav postupni tok olakšava provjeru jer se CSV datoteke mogu ručno pregledati, neuspjelo učitavanje može se ponoviti bez ponovnog generisanja, a iste datoteke mogu poslužiti za ETL i eksperimente spajanja.

Lokalno pokretanje na razvojnoj mašini (uključujući WSL) podržano je radi brze provjere oblika izlaza prije rada na udaljenom klasteru.

## Minimalna shema (`tenants`, `events`, `users`, `global_users`)

Osnovni skup podataka namjerno je kompaktan, ali pruža strukturu potrebnu za provjeru zastarjelosti referentnih podataka, kolociranih spajanja i nekolociranih spajanja s preraspodjelom:

```sql
create table if not exists tenants (
  tenant_id bigint primary key,
  region text not null,
  tenant_tier text not null default 'standard',
  tenant_status text not null default 'active',
  updated_at timestamptz not null default now(),
  dimension_version bigint not null default 1
);

create table if not exists events (
  event_id bigserial,
  tenant_id bigint not null,
  user_id bigint not null,
  value double precision not null,
  created_at timestamptz not null,
  primary key (tenant_id, event_id)
);

create table if not exists users (
  tenant_id bigint not null,
  user_id bigint not null,
  user_segment text not null,
  user_status text not null,
  signup_at timestamptz not null,
  updated_at timestamptz not null,
  primary key (tenant_id, user_id)
);

create table if not exists global_users (
  tenant_id bigint not null,
  user_id bigint not null,
  user_segment text not null,
  user_status text not null,
  home_region text not null,
  signup_at timestamptz not null,
  updated_at timestamptz not null,
  primary key (tenant_id, user_id)
);

select create_reference_table('tenants');
select create_distributed_table('events', 'tenant_id');
select create_distributed_table('users', 'tenant_id', colocate_with => 'events');
select create_distributed_table('global_users', 'user_id');

create index if not exists idx_events_tenant_created_at
  on events (tenant_id, created_at);

create index if not exists idx_users_tenant_segment
  on users (tenant_id, user_segment);

create index if not exists idx_global_users_user_tenant
  on global_users (user_id, tenant_id);
```

Referentni SQL nalazi se u [`sql/minimal_schema.sql`](sql/minimal_schema.sql).

Ključ raspodjele je `tenant_id` jer zadržava podatke istog tenanta na istom rasporedu shardova. Tabela `tenants` postavljena je kao referentna tabela i replicira se na workere. Tabele `events` i `users` predstavljaju kolocirane distribuirane tabele, što omogućava lokalno spajanje činjenica i dimenzije na workerima unutar regionalnog Citus klastera prije nego što GAC primi parcijalne rezultate. Promjenjivi atributi tenanta (`tenant_tier`, `tenant_status`, `updated_at`, `dimension_version`) podržavaju eksperimente sa zastarjelim ETL kopijama i naknadnom konzistentnošću.

Tabela `global_users` je opcionalna tabela za ispitivanje osjetljivosti kojom upravlja varijabla `DATAGEN_ENABLE_GLOBAL_USERS`. Ima isto logičko zrno `(tenant_id, user_id)` kao `users`, ali je distribuirana po `user_id`, tako da spajanje s tabelom `events` (na primjer kroz pogled `mr_joined_events_repartition`) namjerno prekida kolokaciju po `tenant_id`. Podrazumijevano koristi istu kardinalnost po tenantu kao `users`, dok se varijablom `DATAGEN_GLOBAL_USERS_PER_TENANT` može zadati veća ili manja nekolocirana dimenzija bez promjene opsega tabela `events` i `users`.

## Izvršna okruženja

Generator se koristi u dva konteksta.

### 1. Lokalna razvojna mašina

Namijenjena je za razvoj i testiranje generatora, stvaranje malih lokalnih CSV paketa te spajanje na udaljeni koordinator pomoću alata `psql` ili DBeaver preko TLS-a. Tipična veza koristi javnu IPv4 adresu koordinatora, port `6432`, bazu `app`, TLS režim `verify-ca` i lokalno generisani CA certifikat infrastrukture (`../../infra/pki/dev-ca/ca.crt`).

### 2. Udaljeni bazni čvor

Namijenjen je za generisanje stvarnog skupa podataka neposredno uz bazu, čime se izbjegava prenos velikih datoteka s klijentske mašine i pripremaju regionalni isječci za `EU`, `US` ili `APAC`. Predviđeni raspored na čvoru je sljedeći:

- izvorni kod: `/opt/citus-datagen`
- generisani CSV paketi: `/var/lib/citus-datagen/generated/<region>/`
- opcionalni zapisi: `/var/log/citus-datagen/`

## Varijable okruženja

Predložak postavki nalazi se u `.env.example` i kopira se u lokalni `.env`:

```bash
cp .env.example .env
```

Osnovne varijable okruženja:

- `POSTGRES_HOST`
- `POSTGRES_PORT`
- `POSTGRES_USER`
- `POSTGRES_PASSWORD`
- `POSTGRES_DB`
- `PG_BOUNCER_PORT`
- `POSTGRES_SSL_MODE`
- `POSTGRES_SSL_ROOT_CERT`
- `DATAGEN_REGION`
- `DATAGEN_TENANT_START`
- `DATAGEN_TENANT_END`
- `DATAGEN_OUTPUT_DIR`
- `DATAGEN_LOAD_METHOD`

Za brzu lokalnu probu generisanja CSV datoteka bez veze prema bazi dovoljno je smanjiti obim sljedećim postavkama:

- `DATAGEN_TENANT_START=1`
- `DATAGEN_TENANT_END=3`
- `DATAGEN_EVENTS_PER_TENANT=5`
- `DATAGEN_OUTPUT_DIR=generated/local-eu`

Aplikacija učitava varijable iz `.env.development` i `.env`, pri čemu vrijednosti iz `.env` nadjačavaju `.env.development`.

## Radni tok pomoću alata `uv`

Predviđeni postupak na udaljenom čvoru sastoji se od postavljanja koda u `/opt/citus-datagen`, pokretanja `uv sync` i izvršavanja jedne od pomoćnih skripti iz direktorija `bin/`:

- `./bin/load`
- `./bin/reset-and-load`

Obje skripte očekuju postojeće virtuelno okruženje `.venv`, zbog čega korak postavljanja uvijek prethodno izvršava `uv sync`. Za samo generisanje datoteka bez učitavanja može se pozvati direktno:

```bash
uv sync
python main.py generate
```

## Korištenje alata `psql`

### Lokalna povratna veza na udaljenom čvoru

Kada generator radi na istom čvoru kao i PostgreSQL, koristi se lokalna povratna adresa i direktni port baze:

```bash
PGPASSWORD='<password>' \
psql \
  -h 127.0.0.1 \
  -p 5432 \
  -U postgres \
  -d app
```

Za lokalni saobraćaj na istom čvoru TLS nije potreban. Za učitavanje podataka koristi se direktni PostgreSQL port `5432` jer inicijalizacija sheme izvršava Citus DDL naredbe, dok PgBouncer na portu `6432` služi za redovni klijentski saobraćaj i lokalne provjere.

### Udaljeni koordinator preko TLS-a

```bash
export PGHOST='<coordinator-public-ip>'
export PGPORT='6432'
export PGDATABASE='app'
export PGUSER='postgres'
export PGPASSWORD='<password>'
export PGSSLMODE='verify-ca'
export PGSSLROOTCERT='../../infra/pki/dev-ca/ca.crt'

psql
```

Ista veza u jednoj naredbi:

```bash
PGPASSWORD='<password>' \
PGSSLMODE='verify-ca' \
PGSSLROOTCERT='../../infra/pki/dev-ca/ca.crt' \
psql -h '<coordinator-public-ip>' -p 6432 -U postgres -d app
```

## Strategija učitavanja

Osnovni tok namjerno je jednostavan: generišu se `tenants.csv`, `users.csv`, opcionalno `global_users.csv` i `events.csv`, po potrebi se kreira shema, a zatim se podaci učitavaju putem `psql` i naredbe `\copy`.

```bash
uv sync
./bin/load
```

Varijabla `DATAGEN_LOAD_METHOD` bira način učitavanja:

- `csv`: generiše datoteke `tenants.csv`, `users.csv`, opcionalno `global_users.csv` i `events.csv`, a zatim učitava sve datoteke
- `sql`: koristi pakete s PostgreSQL funkcijom `generate_series`
- `copy_pipe`: prosleđuje redove iz prevedenog C++ generatora direktno u `psql \copy`

Ključne varijable za podešavanje obima:

- `DATAGEN_EVENTS_PER_TENANT`: broj događaja po tenantu u tabeli činjenica `events`
- `DATAGEN_USERS_PER_TENANT`: broj korisnika po tenantu u kolociranoj dimenziji `users` i raspon identifikatora korisnika na koje se pozivaju generisani događaji
- `DATAGEN_GLOBAL_USERS_PER_TENANT`: opcionalni obim tabele `global_users`, podrazumijevano jednak `DATAGEN_USERS_PER_TENANT`

Za puno nekolocirano spajanje jedan na jedan potrebno je zadržati `DATAGEN_GLOBAL_USERS_PER_TENANT` jednakim `DATAGEN_USERS_PER_TENANT`. Veće vrijednosti dodaju neuparene globalne korisnike i povećavaju dimenziju, dok manje vrijednosti namjerno smanjuju obuhvat spajanja i predstavljaju varijantu selektivnosti.

## C++ generator `copy_pipe`

Izvorni kod C++ generatora nalazi se u [`tools/cpp/`](tools/cpp/README.md). Program ispisuje CSV redove bez zaglavlja na standardni izlaz radi direktnog spajanja na naredbu `COPY` u PostgreSQL-u i Citusu.

Instalacija alata za prevođenje na Ubuntu 24.04:

```bash
sudo apt update
sudo apt install -y build-essential make postgresql-client
```

Prevođenje binarne datoteke:

```bash
make -C tools/cpp
```

Uključenje u redovni postupak učitavanja:

```env
DATAGEN_LOAD_METHOD=copy_pipe
DATAGEN_DISTRIBUTION=uniform
```

Pokretanje učitavanja:

```bash
./bin/load
```

Za jednostavnu neravnomjernu raspodjelu događaja:

```env
DATAGEN_LOAD_METHOD=copy_pipe
DATAGEN_DISTRIBUTION=hot_tenants
DATAGEN_HOT_TENANT_PCT=1
DATAGEN_HOT_EVENT_PCT=50
```

Ova postavka usmjerava približno 50% generisanih događaja na približno 1% tenanata, pri čemu ukupan broj događaja ostaje jednak proizvodu broja tenanata i `DATAGEN_EVENTS_PER_TENANT`.

Ako tabele već sadrže podatke i potrebna je potpuna ponovna izgradnja:

```bash
uv sync
./bin/reset-and-load
```

Primjer ručnog toka učitavanja:

```bash
psql -h 127.0.0.1 -p 5432 -U postgres -d app -f sql/minimal_schema.sql

psql -h 127.0.0.1 -p 5432 -U postgres -d app \
  -c "\\copy tenants (tenant_id, region, tenant_tier, tenant_status, updated_at, dimension_version) from '/var/lib/citus-datagen/generated/eu/tenants.csv' csv header"

psql -h 127.0.0.1 -p 5432 -U postgres -d app \
  -c "\\copy users (tenant_id, user_id, user_segment, user_status, signup_at, updated_at) from '/var/lib/citus-datagen/generated/eu/users.csv' csv header"

psql -h 127.0.0.1 -p 5432 -U postgres -d app \
  -c "\\copy global_users (tenant_id, user_id, user_segment, user_status, home_region, signup_at, updated_at) from '/var/lib/citus-datagen/generated/eu/global_users.csv' csv header"

psql -h 127.0.0.1 -p 5432 -U postgres -d app \
  -c "\\copy events (event_id, tenant_id, user_id, value, created_at) from '/var/lib/citus-datagen/generated/eu/events.csv' csv header"
```

## Lokalni tok za brzu provjeru

Za lokalnu provjeru bez konekcije prema bazi kopira se `.env.example` u `.env`:

```bash
cp .env.example .env
```

Zatim se postavlja mali testni skup:

```env
DATAGEN_REGION=eu
DATAGEN_TENANT_START=1
DATAGEN_TENANT_END=3
DATAGEN_EVENTS_PER_TENANT=5
DATAGEN_OUTPUT_DIR=generated/local-eu
```

Generisanje datoteka:

```bash
uv sync
python main.py generate
```

Očekivani izlazi su `generated/local-eu/tenants.csv`, `generated/local-eu/users.csv`, `generated/local-eu/global_users.csv` (kada je `DATAGEN_ENABLE_GLOBAL_USERS=true`) i `generated/local-eu/events.csv`. Naredba `generate` samo zapisuje CSV datoteke i ne traži aktivnu PostgreSQL konekciju, dok je veza prema bazi potrebna isključivo za `load` i `reset-and-load`.

## Regionalni rasponi tenanata

U višeregionalnom okruženju svaki region prima vlastiti disjunktni raspon tenanata, na primjer:

- EU koordinator: `DATAGEN_REGION=eu`, `DATAGEN_TENANT_START=1`, `DATAGEN_TENANT_END=1000`
- US koordinator: `DATAGEN_REGION=us`, `DATAGEN_TENANT_START=1001`, `DATAGEN_TENANT_END=2000`

Time podaci ostaju deterministički i bez preklapanja ključeva između regiona.

## Uloga u strukturi paketa

Generator `citus-datagen` zadužen je isključivo za tabele sintetičke regionalne sheme i njihove metapodatke. Podjela odgovornosti u paketu je jasna:

```text
datasets/citus-datagen/ -> tabele i metapodaci sintetičke regionalne sheme
benchmarks/             -> SQL upiti, protokoli mjerenja i skripte opterećenja
infra/                  -> udaljeno postavljanje, konfiguracija klastera i Citracer deploy
```

Dodatni opis dizajna početnog skupa nalazi se u [`docs/minimal-dataset.md`](docs/minimal-dataset.md), pregled svih shema u [`datasets/README.md`](../README.md), a puni popis SQL upita u [katalogu SQL upita](../../benchmarks/KATALOG-UPITA.md).
