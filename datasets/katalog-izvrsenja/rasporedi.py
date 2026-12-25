"""Join archived campaign schedules to cases. Planned conditions retain their source."""
import json
from pathlib import Path


def read(p):
    return json.loads(p.read_bytes())


def entries(db, root):
    faza = Path("dokazi/07-faza2-obuhvat/faza2_live/campaign_plan.json")
    rep = Path("dokazi/06-reprezentacije-v1/rezultati_live/campaign_plan.json")
    prof = Path("local/h1-prenos-profili-v1/plan.json")
    tpch = Path("local/tpch-sf1-prenos/schedule.json")
    coverage = read(root / faza)
    states = {s["state_id"]: s for s in coverage["states"]}
    transfer = {s["state_id"]: (s, b) for b in read(root / rep)["blocks"] for s in b["states"]}
    profiles = read(root / prof)
    steps = {s["id"]: s for s in profiles["steps"]}
    questions = {s["id"]: s for s in read(root / tpch)}
    for rid, corpus, case, phase, variant in db.execute("SELECT run_id,corpus,case_id,phase,variant FROM runs"):
        name = Path(case).name
        state_id, separator, repeat = name.rpartition("__r")
        if not separator or not repeat.isdigit():
            state_id, repeat = name, None
        if corpus == "faza2" and state_id in states:
            s = states[state_id]
            settings = {k: coverage[k] for k in ("reg_work_mem", "wrk_work_mem", "gac_settings")}
            settings.update(scenario=s["scenario"], strategy=s["strategy_name"], role=s["abcd_role"])
            yield (rid, state_id, phase, repeat, s["family_id"], s["schema_name"], s["panel"],
                   s["data_scale"], json.dumps(settings), str(faza))
        elif corpus.startswith("reprezentacije-") and state_id in transfer:
            s, b = transfer[state_id]
            settings = {k: b[k] for k in ("reg_wm", "wrk_wm", "wan_ms")}
            yield (rid, state_id, phase, repeat, s["logical_question_id"], s["schema_name"],
                   b["block_id"], s["data_scale"], json.dumps(settings), str(rep))
        elif corpus == "H1-profili" and name in steps:
            step = steps[name]
            s = profiles["cases"][step["case"]]
            if variant and variant != step["case"]:
                raise ValueError(f"{rid}: {variant} != {step['case']}")
            profile = step["profile"]
            yield (rid, step["case"], step["phase"], str(step["rep"]), s["family"], None,
                   profile, str(s["scale"]), json.dumps(profiles["profiles"][profile]), str(prof))
        elif corpus == "tpch-sf1-prenos" and case.split("/")[0] in questions:
            s = questions[case.split("/")[0]]
            yield (rid, s["id"].split("-")[-1], s["phase"], str(s["rep"]), "Q" + str(s["q"]),
                   "TPC-H", None, "SF=1", None, str(tpch))
