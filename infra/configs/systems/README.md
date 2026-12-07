# Sistemske topologije (`configs/systems/`)

Kanonske YAML datoteke bez sufiksa `.example` predstavljaju konfiguracije koje `Makefile` koristi putem parametra `TOPOLOGY`.

SSH vrijednosti u kanonskim datotekama ostaju zapisane kao `env:` reference. Stvarni javni ključ i lokalna putanja privatnog ključa zadaju se varijablama okruženja:

- `MASTER_REGIMES_SSH_PUBLIC_KEY`
- `MASTER_REGIMES_SSH_PRIVATE_KEY_FILE`

Isto pravilo važi za lokalne liste dozvoljenih IP adresa:

- `MASTER_REGIMES_ADMIN_IPV4_CIDRS`
- `MASTER_REGIMES_DATABASE_CLIENT_IPV4_CIDRS`
- `MASTER_REGIMES_WEB_IPV4_CIDRS`
- `MASTER_REGIMES_GAC_PUBLIC_ACCESS_CIDRS`

| Topologija | Datoteka | Namjena |
| --- | --- | --- |
| `eu-vps-single` | [`eu-vps-single.yml`](eu-vps-single.yml) | Početni EU Citus klaster (jedan koordinator i dva workera) u jednom VPC-u. |
| `eu-us-gac-vps` | [`eu-us-gac-vps.yml`](eu-us-gac-vps.yml) | Dvoregionalna topologija (EU Citus, US Citus i globalni analitički čvor) u istom Vultr `ams` VPC-u. Aktivni profil mašina bira se centralno kroz blok `compute_profiles` i ključ `active_profile`, pri čemu VPS profil koristi `vhf-1c-2gb`, dok je raniji bare-metal profil zabilježen kao `vbm-6c-32gb`. |
| `eu-us-apac-gac-vps` | [`eu-us-apac-gac-vps.yml`](eu-us-apac-gac-vps.yml) | Glavna troregionalna topologija rada od deset čvorova (EU, US i APAC sa po jednim koordinatorom i dva workera te globalni analitički čvor) sa centralnim izborom profila u `compute_profiles`. |

Standardni tok provjere i generisanja lokalnih ulaza koristi sljedeće ciljeve:

```bash
make topology-list
make config-validate TOPOLOGY=eu-vps-single
make config-render TOPOLOGY=eu-vps-single
```

## Izolovane eksperimentalne ćelije

Dodatna instalacija koja radi uporedo s glavnom topologijom (na primjer isti sastav EU, US i GAC na instancama sa 2 vCPU) opisuje se u `configs/cells/<id>.yml` i pokreće ciljevima `make cell-* CELL=<id>`. Svaka ćelija ima vlastiti state, VPC, inventar, `group_vars` i PKI. Detaljna pravila i komande nalaze se u [`configs/cells/README.md`](../cells/README.md). Raniji `topology-scaling` tok ostao je u arhivskom repozitoriju i nije aktivan u ovom paketu.

## Razvojni redoslijed topologija

1. `eu-vps-single`: jedan EU Citus klaster u jednom VPC-u.
2. Jedan regionalni Citus klaster uz lokalni GAC u istom VPC-u.
3. Logički regioni EU, US i APAC te GAC u istom Amsterdam VPC-u radi ponovljive validacije raščlanjivača i eksperimentalnog korpusa.
4. Kontrolisano mrežno kašnjenje i opterećenje putem eksplicitnog podešavanja `tc netem` umjesto nekontrolisanih varijacija javnog interneta.
5. Opciona bare-metal varijanta ili izolovana dvojezgrena ćelija za provjeru hardverske osjetljivosti.
