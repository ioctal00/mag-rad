# Izolovane eksperimentalne ćelije

Izolovana ćelija predstavlja potpunu dodatnu instalaciju (Citus regioni, vlastiti globalni analitički čvor i Citracer kontroler) koja radi uporedo s glavnom topologijom i s njom ne dijeli ništa osim lokalne datoteke okruženja s tajnama i SSH ključa. Služi za provjeru ponašanja sistema na drugačijem hardveru ili drugoj topologiji bez rizika za postojeći klaster i njegove podatke.

| Ćelija | Sastav | Mašine | Procjena troška |
| --- | --- | --- | --- |
| [`eu-us-gac-2c`](eu-us-gac-2c.yml) | Regioni EU i US (po jedan koordinator i dva workera) te vlastiti GAC, sve u AMS | 7 instanci `vhf-2c-2gb` (2 vCPU, 2 GB RAM-a) | približno 0,175 USD po satu |
| [`eu-us-wan-2c`](eu-us-wan-2c.yml) | EU u Amsterdamu (`ams`), US u New Jerseyju (`ewr`), po jedan koordinator i dva workera, te vlastiti GAC uz EU. Ima isti oblik kao `eu-us-gac-2c`, a razlikuje se po stvarnom WAN-u prema US. Do 7. 12. 2026. imala je po tri workera. | 7 instanci `vhf-2c-2gb` | približno 0,175 USD po satu |

PostgreSQL i Citus postavke ćelije moraju biti jednake glavnoj topologiji (`cell.baseline_system`), tako da broj vCPU jezgri ostaje jedina namjerna razlika. Profil `vhf-2c-2gb` zadržava porodicu procesora, količinu memorije i region profila `vhf-1c-2gb`.

## Raspored datoteka

| Komponenta | Glavna topologija | Ćelija `<id>` |
| --- | --- | --- |
| Konfiguracija (Git) | `configs/systems/*.yml` | `configs/cells/<id>.yml` |
| Terraform kod | `terraform/envs/{eu,us,apac}` | `terraform/cell` (jedan korijen za cijelu ćeliju) |
| Terraform state | `terraform/envs/*/terraform.tfstate` | `local/cells/<id>/terraform/terraform.tfstate` |
| Ulazi i planovi | `terraform/envs/*/terraform.tfvars`, `generated/` | `local/cells/<id>/terraform/{cell.tfvars.json,plans/}` |
| Ansible inventar | `ansible/inventory/generated.json` | `local/cells/<id>/ansible/inventory.json` |
| Ansible `group_vars` | `ansible/group_vars/all.yml` | `local/cells/<id>/ansible/group_vars/all.yml` |
| Razvojni CA i certifikati | `pki/dev-ca/` | `local/cells/<id>/pki/dev-ca/` |
| Dodatne tajne (opciono) | `~/.config/master-regimes-infra/env` | `~/.config/master-regimes-infra/cells/<id>.env` |
| Zapis stanja | `local/state-ownership.json` | `local/cells/<id>/cell.json` |

Sadržaj pod `local/` ignorisan je u Gitu. Ćelija nikada ne zapisuje u datoteke glavne topologije.

## Mehanizmi izolacije

- **Imena resursa.** Polje `project_tag` ćelije uvijek ima oblik `mrc-<id>` i ne smije se pojaviti ni u jednoj drugoj konfiguraciji. Svaki Vultr resurs ćelije počinje prefiksom `mrc-<id>-`, dok resursi glavne topologije počinju prefiksom `master-regimes-`.
- **Terraform.** Ćelija ima vlastiti korijenski modul, state, `TF_DATA_DIR` i VPC. Svaki plan prolazi automatsku provjeru i odbija se ako zahvata resurs izvan modula ćelije, resurs bez očekivanog prefiksa ili bilo kakvo brisanje ili zamjenu. Nakon prvog `apply`, `lineage` statea zaključava se u `cell.json`, a state s istim `lineage` identitetom kao glavna topologija biva odbijen.
- **Primjena i gašenje.** Operacije `apply` i `destroy` zahtijevaju sačuvan plan mlađi od sat vremena, nepromijenjen Terraform kod i varijable od trenutka planiranja te eksplicitno `CONFIRM=<id>`. Operacije nad istom ćelijom zaštićene su ekskluzivnim zaključavanjem.
- **Ansible.** Inventar ćelije nosi `infra_inventory_cell`, a njene `group_vars` postavke `infra_config_cell`. Svaki playbook prvo uvozi `playbooks/infra-guard.yml`, koji prekida izvođenje kada se te dvije vrijednosti i `INFRA_CELL` ne podudaraju. Skripta `run_ansible.sh` dodatno odbija inventar iz `local/cells/` ako nije postavljena varijabla `INFRA_CELL`.
- **Make.** Svi ciljevi životnog ciklusa glavne topologije odbijaju parametar `CELL=`. Ciljevi za postavljanje Citracera uz `CELL=<id>` djeluju isključivo nad tom ćelijom.
- **Podaci.** Kontroler ćelije ima `server_id` oblika `<id>-eu-analytics-1`, tako da svako izvršenje i trag nosi oznaku ćelije u kojoj je snimljen.

## Geografski odvojeni regioni

U glavnoj topologiji i u ćeliji `eu-us-gac-2c` US je logički region smješten u AMS. Kada je `vultr_region` nekog regiona različit od regiona sidra, ćelija je geografski odvojena (npr. `eu-us-wan-2c`):

- **VPC po regionu.** Vultr VPC je regionalan, pa takav region dobija vlastiti VPC. Svaki region s vlastitim VPC-om mora imati fiksnu privatnu mrežu `vpc_v4_cidr` (`/16`–`/28`) koja se ne preklapa s ostalima. `cell-validate` to provjerava, jer Citus registracija i Citracer atribucija zavise od jedinstvenih privatnih adresa. GAC mora biti u Vultr regionu sidra i priključen na njegov VPC.
- **WireGuard.** GAC (hub) ima po jednu WireGuard vezu prema svakom čvoru udaljenog regiona (spoke). Veze prenose nepromijenjene privatne VPC adrese: hub usmjerava privatnu `/32` adresu svakog čvora kroz `wg0` sa svojom privatnom adresom kao izvorom, a čvor vraća promet istim putem. FDW, kontroler i agenti zato i dalje koriste `private_ip`, kao unutar jednog VPC-a. Uloge `wireguard_role` i povjerenje prema privatnoj adresi GAC-a upisuje `cells.py` u inventar ćelije. Vultr firewall propušta UDP 51820 samo između GAC-a i tih čvorova. Postgres i agenti nisu izloženi javnoj mreži.
- **Promet.** Citus koordinator i workeri jednog regiona komuniciraju samo kroz svoj VPC. Kroz WAN prolazi samo promet GAC ↔ udaljeni region. FDW unutar tunela i dalje koristi TLS `verify-ca`.
- **Postupak.** Cilj `cell-install` prvo pokreće [`playbooks/cell-wireguard.yml`](../../ansible/playbooks/cell-wireguard.yml), koji na kraju mjeri RTT do svakog udaljenog čvora, a zatim `site.yml`. Veze se mogu ponovo postaviti zasebno ciljem `make cell-wireguard CELL=<id>`. U ćelijama bez udaljenih regiona playbook ništa ne mijenja.

Izmjereno na `eu-us-wan-2c` (2026-12-07): ping GAC → EU koordinator 0,43 ms, GAC → US koordinator 76 ms. `count(*)` nad 10.000 redova kroz FDW traje 9 ms za EU i 389 ms za US.

## Životni ciklus

Komande se pokreću iz direktorija `infra/`. Koraci označeni komentarom `cloud` kreiraju ili brišu cloud resurse i stvaraju trošak.

```sh
make cell-list                                  # pregled ćelija i njihovog stanja
make cell-validate CELL=eu-us-gac-2c            # pravila izolacije i jednakost PostgreSQL postavki
make cell-render   CELL=eu-us-gac-2c            # lokalni ulazi u local/cells/eu-us-gac-2c/
make cell-plan     CELL=eu-us-gac-2c            # Terraform plan, automatska provjera i procjena cijene
# pregledati local/cells/eu-us-gac-2c/terraform/plans/apply.plan.txt
make cell-up       CELL=eu-us-gac-2c CONFIRM=eu-us-gac-2c   # cloud: apply, SSH i cloud-init, site.yml, Citracer stog
make cell-status   CELL=eu-us-gac-2c            # IP adrese, state i posljednji plan
make cell-ping     CELL=eu-us-gac-2c
```

Cilj `cell-up` redom izvršava `cell-apply` (cloud operacija), `cell-install` (PostgreSQL, Citus, PgBouncer, GAC i FDW putem `site.yml`, zatim `verify-citus.yml`) i `citracer-stack-deploy CELL=<id>` (ekstenzija, agenti i kontroler). Svaki korak može se pokrenuti i zasebno. Na isti način rade ciljevi osvježavanja izvornog koda, na primjer `make citracer-agent-source-update CELL=eu-us-gac-2c`.

Gašenje briše sve cloud resurse ćelije, dok glavni klaster ostaje netaknut:

```sh
make cell-destroy-plan CELL=eu-us-gac-2c        # plan smije sadržavati samo brisanja resursa ćelije
make cell-destroy      CELL=eu-us-gac-2c CONFIRM=eu-us-gac-2c
```

### Smanjenje broja workera

Apply plan inače odbija svako brisanje. Zastavica `SCALE_DOWN=1` dozvoljava jedino brisanje viška workera (`vultr_instance.worker[i]`) i WireGuard pravila udaljenih workera koji odlaze. Svako drugo brisanje ili zamjena i dalje se odbija:

```sh
# 1. prije svega: ukloniti tabele čiji su shardovi na workerima koji odlaze, pa
#    SELECT citus_remove_node('<privatna adresa>', 5432); na koordinatoru regiona
# 2. smanjiti worker_count u configs/cells/<id>.yml
make cell-render CELL=<id>
make cell-plan   CELL=<id> SCALE_DOWN=1          # pregledati: samo brisanja workera i njihovih pravila
make cell-apply  CELL=<id> CONFIRM=<id>          # cloud: briše višak servera, osvježava inventar
make cell-wireguard CELL=<id>                    # wg0 bez peerova koji više ne postoje
make citracer-controller-deploy CELL=<id>        # kontroler s novim spiskom čvorova
make cell-verify CELL=<id>
```

Ovako je `eu-us-wan-2c` 7. 12. 2026. prešla s tri na dva workera po regionu.

Prije gašenja potrebno je sačuvati tragove i rezultate s GAC čvora ćelije. Radni direktorij i prazan state ostaju lokalno kao evidencija.

## Pristup kontroleru ćelije

```sh
make cell-tunnel CELL=eu-us-gac-2c              # kontroler ćelije dostupan na http://127.0.0.1:8752
```

Port `8752` ne ometa tunel glavnog kontrolera, a drugi lokalni port može se odabrati parametrom `CELL_TUNNEL_PORT=`. Tunel izlaže HTTP API kontrolera ćelije za `citracer` komandni interfejs ili vanjske klijente. Ako dodatna konfiguracija ćelije definiše vlastiti `CITRACER_SERVER_TOKEN`, klijentski pozivi koriste tu vrijednost u okruženju.

## Tajne

Podrazumijevano ćelija koristi iste lozinke i Citracer tokene kao glavna datoteka okruženja. Za odvojene vrijednosti kreira se datoteka `~/.config/master-regimes-infra/cells/<id>.env` s pravima `chmod 600` (na primjer s varijablama `CITRACER_SERVER_TOKEN`, `CITRACER_AGENT_TOKEN` ili `MASTER_REGIMES_POSTGRES_ADMIN_PASSWORD`). Ta datoteka učitava se poslije glavne i vrijedi isključivo za odgovarajuću ćeliju, bez ispisivanja vrijednosti u izlaz.

## Priprema prije mjerenja

Infrastrukturni dio je automatizovan, dok sljedeće korake operater provjerava prije početka mjerenja:

1. **Skup podataka.** Na koordinatore ćelije potrebno je učitati isti profil, sjeme i broj shardova kao na glavnom klasteru putem generatora [`datasets/citus-datagen/`](../../../datasets/citus-datagen/README.md) (pregled profila i shema u [`datasets/README.md`](../../../datasets/README.md)), kako bi poređenje s glavnim rezultatima bilo metodološki valjano.
2. **GAC objekti nad skupom podataka.** Poslije učitavanja potrebno je provjeriti FDW i ETL objekte koje koriste SQL upiti iz eksperimenta.
3. **Mrežni profil.** Kada glavna mjerenja koriste kontrolisani WAN profil između logičkih regiona, isti profil primjenjuje se i u ćeliji. U geografski odvojenoj ćeliji WAN je stvaran, pa se veštački profil ne dodaje na putanju GAC ↔ udaljeni region.
4. **Vultr ograničenje.** Potrebno je provjeriti da nalog dozvoljava dodatne instance. Pri podizanju `eu-us-wan-2c` Vultr je za paralelno kreiranje više `vhf-2c-2gb` instanci vratio `plan is not available in the selected region`, iako je plan bio dostupan. Ponovljeni `cell-plan` i `cell-up` uz `TF_CLI_ARGS_apply="-parallelism=2"` dovršili su preostale resurse.

## Dodavanje nove ćelije

Za novu ćeliju kopira se postojeći YAML u `configs/cells/<novi-id>.yml` te se prilagođavaju `cell.id`, `system_id: cell-<novi-id>`, `project_tag: mrc-<novi-id>`, regioni i planovi instanci. Prvi region služi kao sidro koje kreira VPC i GAC. Region u drugom Vultr regionu dobija vlastiti VPC i zahtijeva `vpc_v4_cidr` (vidi [Geografski odvojeni regioni](#geografski-odvojeni-regioni)). Nakon izmjene pokreće se provjera `make cell-validate CELL=<novi-id>`.
