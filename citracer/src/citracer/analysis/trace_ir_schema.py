"""Single source of truth for TIR CSV columns and closed categorical vocabularies.

This is the projection contract, not a replacement for the upstream trace schema.
PostgreSQL properties and source evidence deliberately remain extensible JSON.
"""
from __future__ import annotations

import json
from pathlib import Path

from citracer.core.model import TraceContractError


# Each definition carries a unit/type hint and the meaning at the exported boundary.
FIELDS = {
    "plan_id": ("ID", "Identitet jednog snimljenog plana. Veza na statements.plan_id."),
    "statement_id": ("ID", "Identitet vlasnika SQL plana. Nije SQL tekst niti njegov hash."),
    "owner_node_id": ("ID", "Čvor vlasnika plana u entities, operator_execution_graph."),
    "owner_relation": ("text", "Izvorna veza vlasnika i plana, npr. actual_worker_plan."),
    "root_operator_id": ("ID", "Korijen ovog plana. Njegovi uključujući brojači se ne sabiraju s potomcima."),
    "backend_id": ("ID", "Kanonicki backend identitet iz indeksa plana, ne pretpostavljeni globalno jedinstven PID."),
    "operator_id": ("ID", "Čvor operatora u entities i operators."),
    "operator_count": ("count", "Broj operatora evidentiranih u planu, nije mjera troška."),
    "layer": ("enum", "Mjesto i vrsta lokalnog plana. Koordinator nije cijeli region."),
    "region": ("text", "Oznaka geografske ili logičke infrastrukturne cjeline, npr. EU. Nije koordinator niti identitet klastera. Jedan region može imati više Citus klastera."),
    "worker": ("text", "Worker host ili endpoint. U workers je kljuc endpoint ako je poznat."),
    "worker_endpoint": ("text", "Izvorni endpoint workera, zadržan odvojeno od prikaznog imena."),
    "coordinator_id": ("ID", "Identitet konkretne koordinatorske naredbe, veza na coordinators.coordinator_id."),
    "phase_id": ("ID", "Plan kojem je rad pripisan. Veza na scopes.scope_id. Nije potvrda vremenske faze."),
    "group_id": ("ID", "Identitet grupe zajedničkog rada bez jednoznačne pojedinačne naredbe."),
    "attribution": ("enum", "Pouzdanost i opseg pripadnosti. Nepoznata pripadnost nije nula rada."),
    "root_type": ("text", "PostgreSQL vrsta korijenskog operatora. Otvoreni vokabular."),
    "operator_types": ("JSON list", "Različite vrste operatora u planu. Prisustvo ne znači pritisak."),
    "output_rows": ("row emissions", "Actual Rows puta Actual Loops na korijenu/operatoru. Isti red može biti vracen više puta."),
    "base_rows": ("row emissions", "Zbir izlaznih redova osnovnih skenova uz petlje, poslije filtera. Ne svi pregledani redovi niti čitanje međurezultata."),
    "base_rows_status": ("enum", "Razlikuje odsustvo osnovnog skena, izmjeren zbir i nepoznato mjerenje."),
    "base_operator_ids": ("JSON list", "Operatori osnovnih skenova iz kojih je izveden base_rows."),
    "duration_ms": ("ms", "Pojedinačno trajanje SQL izvršenja iz timing_source. Nije CPU, cekanje u redu ni ukupno vrijeme task prijenosa."),
    "input_kind": ("enum", "Osnovni skenovi, međurezultati ili oboje. Različiti ulazi ostaju odvojeni u raspodjelama."),
    "intermediate_operator_ids": ("JSON list", "read_intermediate_result(s) operatori, odvojeni od osnovnih skenova."),
    "intermediate_read_rows": ("row emissions", "Izlazi čitanja međurezultata uz petlje. Nisu novi osnovni redovi."),
    "timing_source": ("text", "Izvor i semantika trajanja. Različiti izvori ne ulaze u isti vremenski percentil."),
    "backend_lineage_id": ("ID", "Izvorni identitet backend linije za provjeru ugniježđenih naredbi."),
    "backend_statement_sequence": ("integer", "Redni broj naredbe u istoj backend liniji."),
    "parent_backend_statement_sequence": ("integer", "Redni broj roditeljske naredbe. Roditelj i potomak nisu aditivni."),
    "query_text": ("SQL text", "SQL taska ili konkretnog lokalnog izvršenja, kada je sačuvan."),
    "settings_snapshot_id": ("ID", "Referenca na efektivne postavke te naredbe. Odsustvo ne znači podrazumijevane postavke."),
    "phase_role_evidence": ("text/JSON", "Izvorna Citus oznaka uloge korijena, bez izmišljanja potpunog faznog rasporeda."),
    "root_resource_scope": ("enum", "Lokalno uključujuće podstablo plana, ne ekskluzivni CPU trošak."),
    "temp_written_blocks": ("blocks", "Temp blokovi upisani u korijenskom lokalnom opsegu. Ne mnoze se petljama niti sabiraju s potomcima."),
    "temp_read_blocks": ("blocks", "Temp blokovi pročitani u korijenskom lokalnom opsegu."),
    "shared_read_blocks": ("blocks", "Blokovi učitani kroz shared buffer read, ne dokaz fizičkog diska zbog OS cache-a."),
    "shared_hit_blocks": ("blocks", "Pogoci u PostgreSQL shared buffers u lokalnom opsegu."),
    "temp_written_bytes": ("B", "Temp blokovi puta dokazani block_size istog backenda. Pouzdano izmjerenih nula blokova daje nula bajtova i bez block_size. Pozitivan broj bez te postavke ostaje nepoznat."),
    "shared_read_share": ("ratio", "shared_read_blocks / (shared_read_blocks + shared_hit_blocks), samo za poznat pozitivan nazivnik."),
    "planned_task_count": ("count", "Broj taskova koji izvor navodi za naredbu, ne broj workera ili shardova."),
    "fdw_path_count": ("count", "Broj FDW grana vezanih za istu koordinatorsku naredbu."),
    "captured_task_count": ("count", "Broj snimljenih task čvorova direktno vezanih za plan naredbe."),
    "remote_task_count": ("count", "Snimljeni direktni taskovi sa execution_site=worker."),
    "remote_tasks_with_unique_statement": ("count", "Udaljeni taskovi jednoznačno vezani za jedno worker izvršenje i obratno."),
    "task_plan_coverage": ("enum", "Pokrivenost opaženih udaljenih taskova. Nije automatski potvrda svih planiranih taskova."),
    "worker_base_rows": ("row emissions", "Zbir osnovnih redova potpunog direktnog udaljenog task opsega. Ne sabira lokalne i interne faze."),
    "worker_base_rows_scope": ("enum", "Uslov pod kojim je worker zbir dozvoljen."),
    "path_id": ("ID", "Jedna FDW dispatch grana globalnog izvršenja."),
    "branch": ("ID", "Izvorni broj/oznaka FDW grane, nije region."),
    "cursor": ("ID", "FDW cursor broj iz izvora, nije samostalni globalni identitet."),
    "candidate_coordinator_ids": ("JSON list", "Koordinatorske naredbe povezane dispatches_to vezom. Više kandidata ne znači više kopija rada."),
    "coordinator_shared_by_paths": ("count", "Koliko grana referencira istu koordinatorsku naredbu."),
    "coordinator_output_rows": ("row emissions", "Izlaz korijena koordinatorske naredbe, ne nuzno sve što je FDW konzumirao."),
    "worker_to_output_ratio": ("ratio", "worker_base_rows / coordinator_output_rows za pozitivan izlaz i jednu granu. Faktor redukcije, ne pritisak."),
    "fdw_bytes_per_worker_base_row": ("B/row emission", "Opaženi FDW bajtovi / pouzdano pripisani osnovni worker redovi iste putanje."),
    "fdw_bytes": ("B", "Broj bajtova FDW granice iz omotača fdw_bytes_measurement. Nije worker payload ni lokalni temp."),
    "fdw_bytes_measurement": ("JSON", "Puna semantika, dostupnost i porijeklo FDW mjerenja."),
    "fdw_emitted_rows": ("row emissions", "Izlazi pripisanih Foreign Scan operatora uz petlje. Ne ukljucuje lokalno odbacene redove."),
    "fetch_batches": ("count", "Broj zabilježenih FDW fetch poziva/serija iz izvora."),
    "fetch_size": ("rows/fetch", "Konfigurirana veličina dohvata, ne stvarni broj redova svakog poziva."),
    "fetched_rows": ("rows", "Stvarni broj redova prenesenih preko FDW kursora u fetch pozivima, bez lokalnog ponavljanja bafera."),
    "local_rescan_count": ("count", "Broj lokalnih ponovnih skeniranja FDW bafera bez zatvaranja udaljenog kursora."),
    "fetch_utilization": ("ratio", "fetched_rows / (fetch_batches * fetch_size) za poznate pozitivne operande. Uvijek u rasponu [0, 1]."),
    "replay_factor": ("ratio", "fdw_emitted_rows / fetched_rows za pozitivan broj dohvaćenih redova. Vrijednost > 1 označava lokalno ponovno skeniranje."),
    "remote_sql": ("SQL text", "SQL poslan koordinatorskoj naredbi ove grane."),
    "fdw_operator_ids": ("JSON list", "Foreign Scan operatori povezani s FDW granom."),
    "work_rollup_policy": ("enum", "Zajednička naredba se prati referencom, njen rad se ne kopira i sabira po granama."),
    "task_id": ("ID", "Identitet logickog citus_task čvora, ne shard ID niti broj pokušaja."),
    "execution_site": ("text", "Mjesto izvršenja iz Citus izvora. Lokalni koordinatorski task nije udaljeni worker task."),
    "shard_id": ("ID", "Stvarno zapisani shard ID. Prazno ne zamjenjujemo pretpostavljenim shardom."),
    "inferred_shard_ids_unverified": ("JSON list", "Izvorne izvedene pretpostavke o shardovima, ne potvrđena veza s tenantom."),
    "payload_bytes": ("B", "Citus result payload taska prema payload_measurement, ne TCP promet."),
    "payload_measurement": ("JSON", "Izvorni mjerni omotac task rezultata, uključujući dostupnost."),
    "observed_worker_execution_ids": ("JSON list", "Worker izvršenja povezana actual_worker_execution vezama, moguće nejednoznačno."),
    "attempt_history": ("enum", "Historija pokušaja nije rekonstruisana iz broja taskova."),
    "measurement_binding": ("enum", "Task metrike se kopiraju samo za jednoznačnu vezu taska i worker SQL izvršenja."),
    "statement_duration_ms": ("ms", "Trajanje jednoznačno vezanog worker SQL izvršenja, ne cijelog task lifecycle-a."),
    "statement_timing_source": ("text", "Izvor statement_duration_ms. Ako nedostaje, trajanje ne ulazi u percentile."),
    "execution_id": ("ID", "Worker execution čvor u entities, vlasnik worker plana."),
    "binding": ("enum", "Vrsta dokazane veze taska/faze/grupe i worker izvršenja."),
    "evidence": ("JSON", "Izvorni atributi veze, bez njihovog pretvaranja u apsolutnu potvrdu."),
    "statement_count": ("count", "Broj snimljenih SQL planova u worker grupi, ne broj nezavisnih eksperimenata."),
    "statement_ids": ("JSON list", "Vlasnici SQL izvršenja ukljucenih u worker red."),
    "aggregation_status": ("enum", "Da li se root brojevi mogu sabrati ili postoji opaženo ugniježđenje."),
    "observed_task_ids": ("JSON list", "Različiti task identiteti povezani s worker redom."),
    "observed_task_count": ("count", "Broj tih opaženih task identiteta, ne konfigurirani shard_count."),
    "sum_statement_ms_not_wall": ("ms", "Zbir pojedinačnih trajanja, ne wall-clock, occupancy ni kriticni put."),
    "base_rows_share": ("ratio", "Worker base_rows / poznati zbir iste naredbe/faze/grupe i vrste ulaza."),
    "temp_written_share": ("ratio", "Worker temp blokovi / poznati pozitivni zbir upisa iste grupe."),
    "largest_statement_base_rows": ("row emissions", "Najveći poznati base_rows jednog SQL izvršenja tog workera."),
    "largest_statement_base_share": ("ratio", "Najveći poznati statement base_rows / potpuni zbir worker grupe."),
    "largest_statement_ids": ("JSON list", "Izvršenja koja dostizu najveći poznati base_rows, uključujući izjednacenja."),
    "metric": ("text", "Ime mjere. Zavisno od tabele pogledati measurements ili definicije kolona statements/tasks."),
    "population": ("enum", "Jedinica raspodjele. Worker zbir, task i pojedinačni SQL nisu ista populacija."),
    "n": ("count", "Broj opaženih članova zadate grupe, uključujući članove bez mjerenja. Nije konfigurirani broj članova."),
    "known_n": ("count", "Broj članova s konačnom nenegativnom vrijednoscu ove mjere."),
    "total": ("metric unit", "Zbir samo ako svi opaženi članovi imaju poznatu vrijednost."),
    "max_share": ("ratio", "Najveći član / potpuni pozitivni zbir. Za jednog člana je 1."),
    "isf": ("ratio", "(n * max_share - 1) / (n - 1), samo n>=2 i potpuni pozitivni zbir. Raspon [0,1]."),
    "reason": ("enum", "Zašto potpuni zbir ili normalizovani skew nije definisan."),
    "missing_n": ("count", "n - known_n. Nedostajuce nije zamijenjeno nulom."),
    "method": ("enum", "Definicija percentila. Empirijski inverzni CDF koristi rang ceil(p*n)."),
    "minimum": ("metric unit", "Najmanja poznata vrijednost."),
    "maximum": ("metric unit", "Najveca poznata vrijednost."),
    "p50": ("metric unit", "50. percentil poznatih članova, donji centralni element za paran broj. Nije interpolirani medijan."),
    "p95": ("metric unit", "95. percentil poznatih članova. Opis traga, ne procjena produkcijskog SLO-a."),
    "p99": ("metric unit", "99. percentil poznatih članova. Za known_n<100 jednak maksimumu."),
    "coverage": ("enum", "Potpunost mjerenja unutar opažene populacije, ne pokrivenost konfiguriranog klastera."),
    "member_ids": ("JSON list", "Svi članovi percentilne grupe. Task ID za taskove, plan ID za worker SQL."),
    "boundary_id": ("ID", "Identitet tipiziranog mjernog zapisa granice."),
    "kind": ("text", "Vrsta iz izvora. U transfers je tip granice, u entities vrsta čvora, u intervals vrsta executor poziva."),
    "source": ("text/JSON", "Izvor zavisi od tabele: endpoint, graf čvor, instrumentacija ili porijeklo napomene."),
    "target": ("ID/JSON", "Ciljni graf čvor u relations, endpoint u transfers."),
    "locality": ("text", "Izvorna lokalnost granice. Lokalni fragment nije mrežni prijenos."),
    "rows": ("row emissions", "Redovi na granici prema njenom measurements omotacu."),
    "bytes": ("B", "Bajtovi odgovarajuce granice. Semantiku obavezno čitati iz measurements, ne sabirati različite vrste."),
    "measurements": ("JSON", "Tipizirane dimenzije mjerenja granice, njihove jedinice i dostupnost."),
    "provenance": ("JSON", "Cijeli izvorni boundary zapis za provjeru porijekla i pripadnosti."),
    "operator_type": ("text", "PostgreSQL Node Type, otvoreni vokabular."),
    "properties": ("JSON", "Izvorne EXPLAIN osobine operatora, ne dodatno spljostene kolone."),
    "evidence_artifact_id": ("ID", "Referenca na izvorni artefakt ako je sačuvana u tragu."),
    "category": ("enum", "Direktna mjera ili izvedeni omjer/konverzija lokalnog ledgera."),
    "value": ("number", "Vrijednost mjere iz lokalnog ledgera. Prazno je nepoznato/neprimjenjivo, ne nula."),
    "unit": ("text", "Jedinica konkretne mjere, ne jedinstvena jedinica za cijelu tabelu."),
    "availability": ("text", "Izvorni status dostupnosti iz lokalnog ledgera, zadržan bez reinterpretacije."),
    "reason_code": ("text", "Izvorni razlog nedostupnosti ili ograničenja mjere."),
    "sources": ("JSON list", "Mjerni izvori pojedinačne mjere ili konverzije."),
    "measurement_kind": ("text", "Izvorna semanticka kategorija brojača iz lokalnog ledgera."),
    "metric_definition_id": ("ID", "Identitet definicije mjere u lokalnom ledgeru."),
    "formula_version": ("text", "Verzija izvorne formule, ne verzija eksperimenta."),
    "scope_semantics": ("text", "Izvorno značenje opsega mjerenja, npr. uključujući operator."),
    "aggregation_law": ("text", "Izvorno pravilo smije li se mjera sabirati."),
    "name": ("text", "Naziv efektivne PostgreSQL/Citus postavke."),
    "setting": ("JSON", "Puna vrijednost i porijeklo postavke konkretnog izvršenja."),
    "clock": ("text", "Vrsta izvornog sata executor intervala."),
    "clock_boot_id": ("ID", "Identitet boot epohe sata. Ne porediti različite epohe direktno."),
    "clock_namespace": ("ID", "Vremenski namespace sata. Nije dokaz sinhronizacije različitih hostova."),
    "complete": ("boolean", "Da li izvor označava skup segmenata kao potpun."),
    "call_index": ("integer", "Redni broj executor poziva u izvršenju."),
    "started_at_unix": ("s", "Zabilježeni zidni početak intervala. Medjuhostovska razlika trazi dokaz poravnanja satova."),
    "finished_at_unix": ("s", "Zabilježeni zidni kraj intervala."),
    "start_monotonic_ns": ("ns", "Početak na monotonom satu, uporediv samo u kompatibilnom domenu sata."),
    "end_monotonic_ns": ("ns", "Kraj na istom monotonom satu."),
    "start_boundary_uncertainty_ms": ("ms", "Izvorna nesigurnost mjerenja početne granice."),
    "end_boundary_uncertainty_ms": ("ms", "Izvorna nesigurnost mjerenja završne granice."),
    "status": ("text", "Izvorni status executor segmenta, npr. completed ili aborted."),
    "graph": ("enum", "Graf u kojem ID ima značenje. Identitet grafa je dio kljuca."),
    "id": ("ID", "Identitet čvora/veze u grafu ili predmet napomene u issues."),
    "attributes": ("JSON", "Izvorni atributi čvora ili veze. Otvoreni, ugnijezdeni ugovor."),
    "relation": ("text", "Vrsta veze iz izvornog grafa, otvoreni vokabular."),
    "semantics": ("JSON/text", "Izvorna semantika veze, ako postoji."),
    "detail": ("JSON/text", "Izvorni detalj problema ili konkretna TIR napomena."),
    "level": ("text", "Vrsta ograničenja, npr. attribution_limit. Nije ocjena pritiska."),
    "meaning": ("text", "Kratko objasnjenje posljedice nedostajuceg izvora."),
    "affected_execution_ids": ("JSON list", "Izvršenja na koja se odnosi napomena o pripadnosti."),
    "scope_id": ("ID", "Identitet snimljenog plana koji sluzi kao opseg grupisanja."),
    "owner_id": ("ID", "Vlasnik opsega u izvornom grafu."),
    "role_evidence": ("text/JSON", "Sačuvana oznaka Citus fazne uloge, ako postoji."),
    "scope_meaning": ("enum", "Opseg plana nije isto što i potpuno izmjerena vremenska faza."),
}
for _metric in ("temp_written_blocks", "temp_read_blocks", "shared_read_blocks", "shared_hit_blocks"):
    FIELDS[_metric + "_status"] = ("text", f"Izvorni reason_code ili availability za {_metric}. Nedostajanje ne pretvara broj u nulu.")

IDENTITY = "backend_id operator_id plan_id root_operator_id statement_id".split()
STATEMENT = """plan_id owner_node_id statement_id owner_relation root_operator_id backend_id
operator_count layer region worker worker_endpoint coordinator_id phase_id group_id attribution
root_type operator_types output_rows base_rows base_rows_status base_operator_ids duration_ms
input_kind intermediate_operator_ids intermediate_read_rows timing_source backend_lineage_id
backend_statement_sequence parent_backend_statement_sequence query_text settings_snapshot_id
phase_role_evidence root_resource_scope temp_written_blocks temp_written_blocks_status
temp_read_blocks temp_read_blocks_status shared_read_blocks shared_read_blocks_status
shared_hit_blocks shared_hit_blocks_status temp_written_bytes shared_read_share""".split()

TABLE_COLUMNS = {
    "gac": STATEMENT,
    "paths": "path_id region branch cursor coordinator_id candidate_coordinator_ids attribution coordinator_shared_by_paths coordinator_output_rows worker_base_rows worker_base_rows_scope worker_to_output_ratio fdw_bytes_per_worker_base_row fdw_bytes fdw_bytes_measurement fdw_emitted_rows fetch_batches fetch_size fetched_rows local_rescan_count fetch_utilization replay_factor remote_sql fdw_operator_ids work_rollup_policy".split(),
    "coordinators": STATEMENT + "planned_task_count fdw_path_count captured_task_count remote_task_count remote_tasks_with_unique_statement task_plan_coverage worker_base_rows worker_base_rows_scope".split(),
    "statements": STATEMENT,
    "tasks": "task_id coordinator_id phase_id region worker execution_site query_text shard_id inferred_shard_ids_unverified payload_bytes payload_measurement observed_worker_execution_ids attempt_history measurement_binding base_rows temp_written_blocks input_kind statement_duration_ms statement_timing_source".split(),
    "bindings": "execution_id task_id coordinator_id phase_id group_id binding evidence".split(),
    "workers": "coordinator_id phase_id group_id worker region input_kind attribution statement_count statement_ids aggregation_status observed_task_ids observed_task_count base_rows intermediate_read_rows temp_written_blocks temp_read_blocks sum_statement_ms_not_wall base_rows_share temp_written_share largest_statement_base_rows largest_statement_base_share largest_statement_ids".split(),
    "distributions": "coordinator_id phase_id group_id metric input_kind population n known_n total max_share isf reason".split(),
    "percentiles": "coordinator_id phase_id group_id input_kind timing_source population metric unit member_ids n known_n missing_n method minimum p50 p95 p99 maximum coverage".split(),
    "transfers": "boundary_id kind region coordinator_id source target locality rows bytes measurements provenance".split(),
    "operators": IDENTITY + "operator_type output_rows properties evidence_artifact_id".split(),
    "measurements": IDENTITY + "metric category value unit availability reason_code sources measurement_kind metric_definition_id formula_version scope_semantics aggregation_law".split(),
    "settings": "plan_id statement_id name setting".split(),
    "intervals": "plan_id statement_id clock clock_boot_id clock_namespace complete source call_index kind started_at_unix finished_at_unix start_monotonic_ns end_monotonic_ns start_boundary_uncertainty_ms end_boundary_uncertainty_ms status".split(),
    "relations": "graph id source target relation attributes semantics".split(),
    "issues": "source detail id group_id affected_execution_ids level meaning".split(),
    "entities": "graph id kind attributes".split(),
    "scopes": "scope_id owner_id layer root_type role_evidence scope_meaning".split(),
}
TABLE_MEANINGS = {
    "gac": "Jedan globalni lokalni plan. Podskup statements, ne dodatna kopija za sabiranje.",
    "paths": "Jedan FDW dispatch. Glavni indeks putanja. Više grana može referencirati istu naredbu.",
    "coordinators": "Jedan korijenski plan koordinatorske naredbe. Podskup statements uz task pokrivenost.",
    "statements": "Jedan snimljeni lokalni SQL plan. Kljuc plan_id. Root brojači ne sabiraju se s operatorima istog plana.",
    "tasks": "Jedan opaženi logicki Citus task. Kljuc task_id. Nije sinonim za shard, worker, pokušaj ili SQL izvršenje.",
    "bindings": "Jedna sačuvana veza task/faza/grupa prema worker izvršenju. Mjerenja ostaju u statements.",
    "workers": "Worker unutar naredbe/faze ili grupe i vrste ulaza. Nerazriješena izvršenja ostaju odvojena.",
    "distributions": "Jedna mjera preko worker zbirnih redova iste naredbe/faze/grupe i vrste ulaza. Nije populacija taskova.",
    "percentiles": "Jedna mjera preko taskova ili worker SQL izvršenja iste naredbe/faze/grupe, vrste ulaza i izvora trajanja. Nikad preko više trace-ova.",
    "transfers": "Jedna tipizirana granica. worker_to_coordinator označava rezultat taska, coordinator_to_gac FDW tok, worker_to_coordinator_repartition dohvat međurezultata na koordinator. Bajtovi različitog fizičkog značenja nisu aditivni. Izvorni nazivi ostaju u provenance.",
    "operators": "Jedan lokalni operator. properties čuva izvorni EXPLAIN detalj.",
    "measurements": "Jedna mjera/konverzija operatora iz local_processing ledgera. metric i unit zajedno određuju značenje.",
    "settings": "Jedna efektivna postavka jednog SQL izvršenja. Prazna tabela znači da nisu sačuvane.",
    "intervals": "Jedan executor segment konkretnog SQL izvršenja. Nema proizvoljnog poravnanja satova različitih masina.",
    "relations": "Jedna izvorna graf veza. graph + id su identitet, source/target referenciraju entities u istom grafu.",
    "issues": "Jedna napomena o dostupnosti, pripadnosti ili izvornoj validaciji. Nije ocjena uspjeha eksperimenta.",
    "entities": "Jedan izvorni graf čvor. Kljuc graph + id, atributi ostaju JSON.",
    "scopes": "Jedan snimljeni koordinatorski plan/opseg, uključujući lokalne taskove i interne planove.",
}

ENUMS = {
    "layer": {
        "gac": "lokalni globalni plan", "coordinator": "korijen koordinatorske naredbe",
        "worker": "worker SQL plan", "coordinator_task": "lokalni task koordinatora",
        "coordinator_stage": "interni koordinatorski plan", "unknown": "neprepoznata vrsta vlasničke veze"},
    "input_kind": {
        "base_relation": "samo osnovni skenovi", "intermediate_result": "samo čitanje međurezultata",
        "base_and_intermediate": "oba tipa ulaza", "other": "nijedan od tih operatora",
        "unknown": "task nema jednoznačno pripisan plan"},
    "attribution": {"attributed": "jedna naredba i opseg", "group_scoped": "samo zajednička grupa",
                    "unresolved": "nema jednoznačne pripadnosti", "own_plan": "vlastiti ne-worker plan"},
    "base_rows_status": {"structurally_absent": "nema osnovnih skenova",
                         "observed": "poznati operandi", "unknown": "nedostajuci operandi ili nevalidan opseg"},
    "aggregation_status": {"observed_statements_only": "samo snimljene naredbe",
                           "nested_statements_not_additive": "opaženo ugniježđenje, zbir potisnut"},
    "measurement_binding": {"unique_worker_statement": "jednoznačna veza u oba smjera",
                            "not_uniquely_measured": "nije dozvoljeno prepisati task mjere"},
    "task_plan_coverage": {"matched_observed_remote_tasks": "svi opaženi udaljeni taskovi povezani",
                           "no_remote_task_boundary": "nema direktnih udaljenih taskova",
                           "partial_or_group_scoped": "nepotpune ili grupne veze"},
    "worker_base_rows_scope": {"complete_direct_remote_tasks": "potpun direktni udaljeni opseg",
                               "not_a_complete_direct_remote_task_scope": "uslov za zbir nije ispunjen"},
    "binding": {"actual_worker_execution": "task veza", "repartition_stage_worker_execution": "fazna veza",
                "group_scoped_worker_execution": "grupna veza"},
    "category": {"measurements": "direktna lokalna mjera", "ratios_and_conversions": "izvedena vrijednost"},
    "graph": {"operator_execution_graph": "graf izvršavanja i operatora",
              "intermediate_result_graph": "graf međurezultata"},
    "population": {"observed_workers_not_configured_cluster": "worker zbirni redovi",
                   "observed_tasks": "snimljeni logicki taskovi", "observed_worker_statements": "snimljeni worker SQL planovi"},
    "reason": {"missing_members_or_measurements": "nema potpunog zbira", "zero_total": "zbir nula",
               "single_observed_member": "ISF nema smisla za jednog člana"},
    "coverage": {"complete_observed_population": "svi opaženi članovi imaju mjerenje",
                 "partial_observed_population": "samo dio ima mjerenje", "unavailable": "nijedno upotrebljivo mjerenje"},
    "method": {"empirical_inverse_cdf": "sortiraj poznatih n vrijednosti i uzmi ceil(p*n)-ti član"},
    "attempt_history": {"unavailable": "nije rekonstruisana"},
    "root_resource_scope": {"inclusive_local_plan_subtree_not_exclusive_cpu": "uključujući lokalni opseg"},
    "work_rollup_policy": {"follow_coordinator_reference_do_not_sum_shared_paths": "referenca bez kopiranja rada"},
    "scope_meaning": {"captured_plan_scope_not_complete_temporal_phase": "plan, ne potpuna vremenska faza"},
}


def validate_tables(tables):
    if set(tables) != set(TABLE_COLUMNS):
        raise TraceContractError("TIR tables differ from the central column dictionary")
    for table, rows in tables.items():
        allowed = set(TABLE_COLUMNS[table])
        for row in rows:
            if extra := set(row) - allowed:
                raise TraceContractError(f"undocumented TIR columns in {table}: {sorted(extra)}")
            for name, value in row.items():
                if name in ENUMS and value is not None and value not in ENUMS[name]:
                    raise TraceContractError(f"invalid TIR enum {table}.{name}: {value!r}")


def dictionary():
    return {"schema": "citracer-tir-v1", "revision": 3,
            "null_semantics": "CSV blank is unknown/not applicable, never an inferred zero",
            "enums": ENUMS,
            "tables": {name: {"row_meaning": TABLE_MEANINGS[name], "columns": [
                {"name": field, "unit_or_type": FIELDS[field][0], "meaning": FIELDS[field][1],
                 "enum": list(ENUMS[field]) if field in ENUMS else None}
                for field in fields]} for name, fields in TABLE_COLUMNS.items()}}


def write_dictionary(output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    doc = dictionary()
    (output / "schema.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
    lines = ["# TIR: centralni rječnik kolona", "",
             "Generisano iz `src/citracer/analysis/trace_ir_schema.py`. Ne uredjivati kopije rucno. "
             "Isti ugovor određuje CSV zaglavlja, enum provjeru i [mašinski rječnik](schema.json).",
             "", "## Kako čitati tabele", "",
             "Počnite od `paths`, slijedite `coordinator_id`, pa `tasks`, `bindings` i `statements`. "
             "`workers` sabira samo pripisani opseg, a `operators` otvara detalje plana. "
             "`gac` i `coordinators` su pogledi na `statements`, ne dodatni rad za sabiranje.", "",
             "Prazna celija znači nepoznato ili neprimjenjivo, uz status gdje postoji. "
             "Broj 0 je poznata nula. JSON liste i objekti ostaju JSON u CSV celiji. "
             "Prazna tabela ima ista zaglavlja kao popunjena. Jedinica `row emissions` znači "
             "koliko puta su redovi izašli iz operatora, uključujući ponovna izvršavanja. "
             "To nije broj različitih redova niti svih redova pregledanih prije filtera.", "",
             "Enum je zatvoreni skup vrijednosti u TIR projekciji. Izvorni operatori, vrste graf "
             "veza, kodovi dostupnosti, postavke i JSON dokazi ostaju otvoreni vokabular "
             "kolektora. Dodavanje nove CSV kolone bez dopune ovog ugovora prekida izvoz.", "",
             "## Pregled tabela", "", "| Tabela | Jedan red predstavlja |", "|---|---|"]
    lines += [f"| [{t}](#{t}) | {TABLE_MEANINGS[t]} |" for t in TABLE_COLUMNS]
    for table, fields in TABLE_COLUMNS.items():
        lines += ["", f"## {table}", "", TABLE_MEANINGS[table], "",
                  "| Kolona | Jedinica / tip | Značenje |", "|---|---|---|"]
        for name in fields:
            unit, meaning = FIELDS[name]
            enum_note = f" Enum: [vrijednosti](#enum-{name.replace('_', '-')})." if name in ENUMS else ""
            lines.append(f"| `{name}` | {unit} | {meaning}{enum_note} |")
    lines += ["", "## Enum vrijednosti"]
    for name, values in ENUMS.items():
        lines += ["", f"### Enum {name.replace('_', '-')}", "",
                  "| Vrijednost | Značenje |", "|---|---|"]
        lines += [f"| `{v}` | {meaning} |" for v, meaning in values.items()]
    (output / "COLUMN-DICTIONARY.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Generate the TIR column dictionary")
    parser.add_argument("--output", type=Path, required=True)
    write_dictionary(parser.parse_args().output)
