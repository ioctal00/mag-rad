# Citracer infrastruktura (`infra/`)

Ovaj direktorij obuhvata Terraform i Ansible konfiguracije, skripte za pripremu okruženja i operativni [`Makefile`](Makefile) za podizanje, konfiguraciju i gašenje distribuiranih PostgreSQL 18 i Citus 14 klastera (jedan region EU, dvoregionalna postavka EU i US uz GAC, troregionalna postavka EU, US i APAC uz GAC te izolovanih dvojezgrenih ćelija) i kompletnog Citracer stoga (`citracer_pg`, `citracer-agent` i `citracer-server`).

## 1. Preduslovi i lokalno postavljanje okruženja

Potrebni alati na upravljačkoj mašini su `terraform`, `ansible-playbook`, `uv` (Python 3.12 ili noviji), `ssh`, `openssl` i Vultr API nalog.

```sh
# 1. Instalacija lokalnih Python zavisnosti infrastrukture
(cd infra && uv sync --locked)

# 2. Interaktivno postavljanje lokalnih ENV varijabli (piše u ~/.config/master-regimes-infra/env, 0600)
#    Kompletan popis varijabli nalazi se u infra/.env.example.
make -C infra configure-env
. "$HOME/.config/master-regimes-infra/env"

# 3. Provjera lokalne konfiguracije, Python testova i sintakse skripti (bez cloud izmjena)
make -C infra test
make -C infra topology-list
make -C infra cell-list
bash -n infra/common-scripts/*.sh
```

## 2. Podizanje i gašenje glavnih topologija (`terraform/envs/`)

Prije prvog podizanja u svježem klonu potrebno je inicijalizovati lokalno vlasništvo nad Terraform stanjem (postupak odbija prepisivanje ako već postoji lokalni `terraform.tfstate`):

```sh
make -C infra state-init-fresh
```

Podržane sistemske konfiguracije u [`configs/systems/`](configs/systems/README.md):

- `eu-vps-single`: jedan EU region (jedan koordinator i dva workera).
- `eu-us-gac-vps`: regioni EU i US s globalnim analitičkim čvorom (GAC) i kontrolerom.
- `eu-us-apac-gac-vps`: proširenje postavke EU, US i GAC trećim APAC regionom (glavna topologija rada od deset čvorova).

Tipičan životni ciklus obuhvata planiranje, podizanje, postavljanje Citracera i gašenje:

```sh
# EU + US + GAC osnovna topologija
make -C infra eu-us-gac-vps-plan
make -C infra eu-us-gac-vps-up
make -C infra citracer-stack-deploy TOPOLOGY=eu-us-gac-vps

# Proširenje trećim regionom (APAC)
make -C infra eu-us-apac-gac-vps-extend
make -C infra citracer-stack-deploy TOPOLOGY=eu-us-apac-gac-vps

# Gašenje APAC proširenja i osnovne topologije
make -C infra eu-us-apac-gac-vps-apac-down
make -C infra eu-us-gac-vps-down
```

## 3. Izolovane eksperimentalne ćelije (`terraform/cell/`, `configs/cells/`)

Izolovane ćelije (na primjer `eu-us-gac-2c`: sedam instanci sa po 2 vCPU i 2 GiB RAM-a u AMS, ili geografski odvojena `eu-us-wan-2c`: EU u AMS i US u EWR, po dva workera, povezani WireGuardom preko GAC-a) čuvaju vlastiti Terraform state, Ansible inventar, `group_vars` i PKI isključivo pod ignorisanim direktorijem `infra/local/cells/<id>/` i ne dijele resurse s glavnom topologijom. Detaljne upute nalaze se u [`configs/cells/README.md`](configs/cells/README.md).

```sh
make -C infra cell-validate     CELL=eu-us-gac-2c
make -C infra cell-render       CELL=eu-us-gac-2c
make -C infra cell-plan         CELL=eu-us-gac-2c
make -C infra cell-up           CELL=eu-us-gac-2c CONFIRM=eu-us-gac-2c
make -C infra cell-status       CELL=eu-us-gac-2c
make -C infra cell-tunnel       CELL=eu-us-gac-2c
make -C infra cell-destroy-plan CELL=eu-us-gac-2c
make -C infra cell-destroy      CELL=eu-us-gac-2c CONFIRM=eu-us-gac-2c
```

## 4. Struktura direktorija

| Putanja | Sadržaj |
| --- | --- |
| [`Makefile`](Makefile) | Jedinstveni komandni interfejs za Terraform, Ansible, ćelije i postavljanje Citracera. |
| [`.env.example`](.env.example) | Predložak svih ENV varijabli koje čita `common-scripts/configure_env.sh`. |
| [`common-scripts/`](common-scripts/) | Skripte za `configure_env.sh`, životni ciklus (`up_*`, `destroy_*`, `extend_*`), `run_ansible.sh`, `state_ownership.py` i čekanje SSH i cloud-init spremnosti. |
| [`configs/systems/`](configs/systems/README.md) | Deklarativne konfiguracije glavnih topologija (`eu-vps-single`, `eu-us-gac-vps`, `eu-us-apac-gac-vps`). |
| [`configs/cells/`](configs/cells/README.md) | Konfiguracije izolovanih ćelija (`eu-us-gac-2c.yml`) i pravila izolacije. |
| [`terraform/`](terraform/) | Moduli i okruženja (`envs/{eu,us,apac}`, `cell`, `modules/`, `route53/`). |
| [`ansible/`](ansible/) | Playbookovi (`site.yml`, `verify-citus.yml`, `citracer-*.yml`, `infra-guard.yml`) i uloge za PostgreSQL i Citus, PgBouncer, GAC i FDW, `citracer_pg`, agente i kontroler. |
| [`src/master_regimes_infra/`](src/master_regimes_infra/) | Python komandni interfejs za validaciju i renderovanje konfiguracija, generisanje inventara i upravljanje ćelijama. |
| [`tests/`](tests/) | Offline jedinični i ugovorni testovi (`make -C infra test`). |

## 5. Operativna pravila i zaštita stanja

- **Lokalni Terraform state i tajne:** datoteke stanja (`*.tfstate`), varijable (`*.tfvars`), generisani Ansible inventar, `group_vars` i PKI certifikati nisu verzionisani u Gitu i čuvaju se lokalno (uz ignorisani zapis `local/state-ownership.json`). Skripta `common-scripts/state_ownership.py` provjerava vlasništvo nad stanjem prije izvršavanja `Makefile` ciljeva i odbija prepisivanje postojećeg lokalnog statea; istim stanjem smije upravljati samo jedan operater.
- **Izolacija ćelija:** ćelije koriste isključivo `terraform/cell`, `make cell-* CELL=<id>` i radni prostor pod `local/cells/<id>/`. Kopiranje statea, inventara, `group_vars` ili PKI datoteka između ćelije i glavne topologije nije dopušteno, a svaki playbook započinje uvozom `playbooks/infra-guard.yml`.
- **Sigurnost izmjena:** operacije `apply`, `up`, `down`, `cell-up` i `cell-destroy` mijenjaju ili gase cloud resurse i izvršavaju se samo nakon pregleda Terraform plana. Lokalna provjera koda (`make -C infra test`, `bash -n infra/common-scripts/*.sh`, Ansible `--syntax-check` i `terraform validate`) ne mijenja aktivnu infrastrukturu.
