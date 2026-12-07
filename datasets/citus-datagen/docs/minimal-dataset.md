# Plan minimalnog skupa podataka

Ovaj dokument opisuje početni, namjerno jednostavan sintetički skup podataka (`tenants`, `events`, `users`, `global_users`) dizajniran za infrastrukturu i eksperimente magistarskog rada.

## Stanje implementacije

Direktorij sadrži potpunu osnovnu implementaciju ovog plana:

- komande komandnog interfejsa `generate`, `load` i `reset-and-load`
- generisanje CSV datoteka za `tenants`, `users`, opcionalno `global_users` i `events`
- kreiranje sheme iz [`sql/minimal_schema.sql`](../sql/minimal_schema.sql)
- učitavanje putem alata `psql` i naredbe `\copy`
- konfiguracija izvršavanja putem varijabli okruženja

## Namjena skupa podataka

Osnovni skup podataka ne modeluje složen poslovni domen u punoj širini, nego stvara determinističke i ponovljive podatke potrebne za eksperimente s `postgres_fdw`, ETL i postupcima spajanja, analizu planova izvršenja putem `EXPLAIN` te provjeru učitavanja i particionisanja u Citusu. Upravo zato skup smije biti kompaktan i sintetički, sve dok je potpuno predvidiv i lak za ponovno generisanje.

## Ciljna baza

Ciljna baza podataka je `app` na regionalnom Citus koordinatoru, uz instaliran PostgreSQL i Citus, PgBouncer na portu `6432`, omogućen TLS za udaljene klijente i dozvoljen lokalni pristup na istom čvoru.

Za pokretanje generatora neposredno na čvoru koordinatora preferira se direktna lokalna konekcija (`127.0.0.1`, port `5432`, baza `app`), čime se izbjegavaju ograničenja transakcijskog udruživanja veza u PgBounceru tokom izvođenja Citus DDL naredbi.

## Minimalna shema

Osnovne tabele sheme:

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

Ključne dizajnerske odluke ove sheme:

- tabela `tenants` služi kao mala promjenjiva referentna tabela replicirana na sve radne čvorove.
- tabela `events` je namjerno uska kako bi unos ostao brz, a distribuirana je po `tenant_id`.
- tabela `users` predstavlja dimenziju korisnika distribuiranu po `tenant_id` i kolociranu s tabelom `events`.
- tabela `global_users` je opcionalna i distribuirana po `user_id`, namjerno nekolocirana s tabelom `events` radi ispitivanja nekolociranih spajanja (uključujući regionalni pogled `mr_joined_events_repartition`) kada je postavljeno `DATAGEN_ENABLE_GLOBAL_USERS=true`.
- kolona `events.event_id` daje svakom događaju stabilan tehnički identitet, a primarni ključ uključuje `tenant_id` kao uslov jedinstvenosti u distribuiranoj Citus tabeli.
- indeks `idx_events_tenant_created_at` podržava vremenske upite po tenantu, dok `idx_users_tenant_segment` podržava kolocirana spajanja po segmentu.
- promjenjivi atributi u tabeli `tenants` omogućavaju eksperimente sa zastarjelim ETL kopijama i naknadnom konzistentnošću.

## Oblik generisanih podataka

Generator za svaki tenant proizvodi jedan red u tabeli `tenants`, broj redova zadan varijablom `DATAGEN_USERS_PER_TENANT` u tabeli `users`, opcionalno odgovarajući broj redova u tabeli `global_users` te zadani broj redova u tabeli `events`.

Osnovna pravila generisanja:

- `event_id` je generisani tehnički identifikator reda unutar CSV paketa.
- `user_id` se bira pseudoslučajno unutar malog raspona po tenantu.
- `user_segment` i `user_status` raspoređuju se deterministički po kategorijama.
- `tenant_tier`, `tenant_status` i `dimension_version` određuju se deterministički.
- `value` je numerička mjera s pokretnim zarezom.
- `created_at` raspoređuje se unutar zadanog sintetičkog vremenskog prozora.

Primjer početne konfiguracije obuhvata tenante od 1 do 1.000 za EU, 1 do 50 korisnika po tenantu, 100 događaja po tenantu i vremenski prozor od posljednjih 30 dana.

## Priprema na disku

CSV način rada zapisuje generisane podatke na disk prije uvoza. Preporučeni raspored na udaljenim čvorovima je sljedeći:

- `/var/lib/citus-datagen/generated/eu/tenants.csv`
- `/var/lib/citus-datagen/generated/eu/users.csv`
- `/var/lib/citus-datagen/generated/eu/global_users.csv` (kada je omogućeno)
- `/var/lib/citus-datagen/generated/eu/events.csv`
- `/var/lib/citus-datagen/generated/us/tenants.csv`
- `/var/lib/citus-datagen/generated/us/users.csv`
- `/var/lib/citus-datagen/generated/us/global_users.csv` (kada je omogućeno)
- `/var/lib/citus-datagen/generated/us/events.csv`

Ovakva priprema omogućava pregled generisanih datoteka prije učitavanja, ponavljanje neuspjelog uvoza bez ponovnog generisanja, ponovnu upotrebu istih datoteka u ETL eksperimentima i jednostavan unos putem `psql \copy`. Za lokalne probe dovoljan je lokalni direktorij poput `generated/local-eu/`.

## Učitavanje putem alata `psql`

Osnovna putanja učitavanja oslanja se na standardni `psql` radi jednostavnosti i prozirnosti komandi. Redoslijed koraka je kreiranje sheme, učitavanje `tenants.csv`, učitavanje `users.csv`, opcionalno učitavanje `global_users.csv`, učitavanje `events.csv` i izvršavanje provjernih upita.

Ugovor ponašanja naredbi i pomoćnih skripti (`./bin/load` i `./bin/reset-and-load`):

1. `generate` samo zapisuje CSV datoteke.
2. `load` (i `./bin/load`) odbija uvoz ako tabele `tenants`, `users` ili `events` već sadrže redove.
3. `reset-and-load` (i `./bin/reset-and-load`) izričito briše tabele skupa podataka, ponovo kreira shemu i ponovo učitava podatke.

Primjer pojedinačnih naredbi:

```bash
PGPASSWORD='<password>' \
psql -h 127.0.0.1 -p 5432 -U postgres -d app -f sql/minimal_schema.sql

PGPASSWORD='<password>' \
psql -h 127.0.0.1 -p 5432 -U postgres -d app \
  -c "\\copy tenants (tenant_id, region, tenant_tier, tenant_status, updated_at, dimension_version) from '/var/lib/citus-datagen/generated/eu/tenants.csv' csv header"

PGPASSWORD='<password>' \
psql -h 127.0.0.1 -p 5432 -U postgres -d app \
  -c "\\copy users (tenant_id, user_id, user_segment, user_status, signup_at, updated_at) from '/var/lib/citus-datagen/generated/eu/users.csv' csv header"

PGPASSWORD='<password>' \
psql -h 127.0.0.1 -p 5432 -U postgres -d app \
  -c "\\copy global_users (tenant_id, user_id, user_segment, user_status, home_region, signup_at, updated_at) from '/var/lib/citus-datagen/generated/eu/global_users.csv' csv header"

PGPASSWORD='<password>' \
psql -h 127.0.0.1 -p 5432 -U postgres -d app \
  -c "\\copy events (event_id, tenant_id, user_id, value, created_at) from '/var/lib/citus-datagen/generated/eu/events.csv' csv header"
```

## Regionalni rasponi iz Ansible konfiguracije

Za svaki regionalni čvor Ansible prosljeđuje osnovne parametre `DATAGEN_REGION`, `DATAGEN_TENANT_START`, `DATAGEN_TENANT_END` i `DATAGEN_OUTPUT_DIR`:

```env
DATAGEN_REGION=eu
DATAGEN_TENANT_START=1
DATAGEN_TENANT_END=1000
DATAGEN_OUTPUT_DIR=/var/lib/citus-datagen/generated/eu
```

Odgovarajuća konfiguracija za drugi region:

```env
DATAGEN_REGION=us
DATAGEN_TENANT_START=1001
DATAGEN_TENANT_END=2000
DATAGEN_OUTPUT_DIR=/var/lib/citus-datagen/generated/us
```

## Smjernice za TLS

### Na udaljenom čvoru

Kada se generator izvršava na istom čvoru kao PostgreSQL i povezuje na `127.0.0.1:5432`, TLS može ostati isključen:

```env
POSTGRES_SSL_MODE=disable
POSTGRES_SSL_ROOT_CERT=
```

### S lokalne razvojne mašine

Pri spajanju na udaljeni koordinator preko javne IP adrese koristi se lokalni razvojni CA certifikat infrastrukture:

```env
POSTGRES_SSL_MODE=verify-ca
POSTGRES_SSL_ROOT_CERT=../../../infra/pki/dev-ca/ca.crt
```

Ova postavka služi za ručne provjere alatom `psql` ili klijentom DBeaver. Za lokalno testiranje same naredbe `generate` konekcija i TLS nisu potrebni.

## Provjerni upiti

Nakon učitavanja provjeravaju se kardinalnost i raspodjela:

```sql
select count(*) from tenants;
select count(*) from events;
select region, count(*) from tenants group by region order by region;
select tenant_id, count(*) from events group by tenant_id order by tenant_id limit 10;
```

Osnovna provjera plana izvršenja:

```sql
explain analyze
select tenant_id, count(*)
from events
where created_at >= now() - interval '7 days'
group by tenant_id
order by tenant_id
limit 20;
```

## Granica opsega

Ovaj dokument definiše isključivo minimalnu osnovnu shemu i ne obuhvata složene poslovne entitete, referencijalni integritet višeg nivoa niti pozadinske radnike za paralelno učitavanje. Cjelokupni pregled skupa podataka i C++ generatora nalazi se u [`citus-datagen/README.md`](../README.md).
