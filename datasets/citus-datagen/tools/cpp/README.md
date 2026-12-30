# C++ `COPY` generator

Ovaj direktorij sadrži izvorni kod prevedenog generatora `copy_pipe` koji se koristi za brzo učitavanje velikih skupova podataka u Citus.

## Alati za izgradnju

Na operativnom sistemu Ubuntu 24.04 instaliraju se sljedeći paketi:

```bash
sudo apt update
sudo apt install -y build-essential make postgresql-client
```

Potrebni alati:

- `g++` s podrškom za standard C++17
- `make`
- `psql` iz paketa `postgresql-client`

Vanjske C++ biblioteke nisu potrebne.

## Izgradnja

```bash
make -C tools/cpp
```

Izgradnja stvara izvršnu datoteku:

```text
tools/cpp/citus_datagen
```

Program koristi isključivo standardnu C++ biblioteku. Iako binarna datoteka prevedena na Ubuntu 22.04 obično radi na Ubuntu 24.04 zbog povezivanja sa starijom verzijom biblioteke `glibc`, preporučeni postupak je prevođenje direktno na koordinatoru na kojem se generator izvršava.

## Ručna upotreba

Tabela `tenants`:

```bash
tools/cpp/citus_datagen \
  --table tenants \
  --region eu \
  --tenant-start 1 \
  --tenant-end 1000
```

Tabela `users`:

```bash
tools/cpp/citus_datagen \
  --table users \
  --tenant-start 1 \
  --tenant-end 1000 \
  --users-per-tenant 50 \
  --lookback-days 30 \
  --seed 42
```

Opcionalna nekolocirana tabela `global_users`:

```bash
tools/cpp/citus_datagen \
  --table global_users \
  --region eu \
  --tenant-start 1 \
  --tenant-end 1000 \
  --users-per-tenant 50 \
  --lookback-days 30 \
  --seed 42
```

Tabela `events`:

```bash
tools/cpp/citus_datagen \
  --table events \
  --tenant-start 1 \
  --tenant-end 1000 \
  --events-per-tenant 100 \
  --users-per-tenant 50 \
  --lookback-days 30 \
  --seed 42
```

Generator ispisuje CSV redove bez zaglavlja na standardni izlaz, pa je namijenjen za spajanje putem cijevi u `psql`:

```bash
tools/cpp/citus_datagen --table events ... \
| psql -d app -c "\\copy events (event_id, tenant_id, user_id, value, created_at) from stdin csv"
```

Postavka `DATAGEN_LOAD_METHOD=copy_pipe` izvršava ovaj tok automatski kroz Python komandni interfejs opisan u [`citus-datagen/README.md`](../../README.md).

Trenutni raspored kolona za `COPY`:

```text
tenants:
  tenant_id, region, tenant_tier, tenant_status, updated_at, dimension_version

users:
  tenant_id, user_id, user_segment, user_status, signup_at, updated_at

global_users:
  tenant_id, user_id, user_segment, user_status, home_region, signup_at, updated_at

events:
  event_id, tenant_id, user_id, value, created_at
```
