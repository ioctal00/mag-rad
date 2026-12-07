"""Izdvajanje malih ulaza iz originalne arhive kampanje sa 14 shardova."""
import argparse
import csv
import hashlib
import json
from pathlib import Path
import re

import yaml

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
ENV = ROOT / "benchmarks/reprezentacije-v1/inventar/corpus_environment.csv"
REGIONS = ("eu", "us", "apac")
FIELDS = ("delay_ms", "jitter_ms", "loss_percent", "bandwidth_mbit")


def read_csv(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def write_csv(path, rows):
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def extract(campaign, output, env_output):
    merged = campaign / "campaigns/merged-analysis"
    states, diffs, details = (merged/n for n in ("corpus-state-summary.csv", "corpus-diff-summary.csv", "corpus-cohort-diffs.jsonl"))
    sources = [states, diffs, details]
    scales = {}
    for row in read_csv(states):
        tokens = re.findall(r"(?:^|-)(small|medium|large|xlarge)(?=-|$)", row["phase"])
        if len(tokens) != 1 or row["state_id"] in scales:
            raise ValueError(row["state_id"])
        scales[row["state_id"]] = tokens[0]
    env = {}
    for file in sorted((campaign/"specs").glob("*/suite.yml")):
        panel = file.with_name("panel.json")
        sources.extend([file, panel])
        suite = yaml.safe_load(file.read_text())
        for execution in json.loads(panel.read_text())["executions"]:
            sid = file.parent.name + ":" + execution["execution_id"]
            if sid in env:
                raise ValueError(sid)
            name = execution["required_state"]
            state = suite["states"][name]
            net = state.get("network", suite["defaults"]["network"])
            if net["action"] not in {"reset", "apply"}:
                raise ValueError(net)
            fdw = suite["defaults"]["fdw_server_options"] | state.get("fdw_server_options", {})
            row = dict(state_id=sid, required_state=name, data_scale=scales[sid], fetch_size=fdw["fetch_size"])
            for region in REGIONS:
                applied = net["action"] == "apply" and region in net["target_region_ids"]
                for field in FIELDS:
                    row[region+"_"+field] = net["configured_"+field] if applied else 0
            env[sid] = row
    if len(env) != 500 or env.keys() != scales.keys():
        raise ValueError("Nepotpuna veza između stanja i protokola")
    write_csv(env_output, [env[k] for k in sorted(env)])
    reviews = {}
    for line in details.read_text().splitlines():
        r = json.loads(line)
        if r["comparison_id"] in reviews:
            raise ValueError(r["comparison_id"])
        reviews[r["comparison_id"]] = r
    table = []
    for row in read_csv(diffs):
        detail = reviews.pop(row["comparison_id"])
        if any(row[k] != detail[k] for k in ("before_execution_id", "after_execution_id", "logical_question_id")):
            raise ValueError(row["comparison_id"])
        table.append(dict(comparison_id=row["comparison_id"], question=row["logical_question_id"],
                          before=detail["before_state_id"], after=detail["after_state_id"],
                          action=detail["declared_action"]["action_id"],
                          **{k:row[k] for k in ("result_check_status","changed_candidates","changed_domains",
                                                "repeat_supported_physical_changes","timing_and_scheduling_context_changes")}))
    if reviews or len(table) != 126:
        raise ValueError("Nepotpuni diff parovi")
    write_csv(output/"diff-126.csv",table)
    manifest = {str(p.relative_to(campaign)): hashlib.sha256(p.read_bytes()).hexdigest() for p in sources}
    (output/"izvorne-datoteke.json").write_text(json.dumps(manifest, indent=2, sort_keys=True)+"\n")


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("kampanja", type=Path)
    p.add_argument("--ulazi", type=Path, default=HERE / "ulazi")
    p.add_argument("--okruzenje", type=Path, default=ENV)
    args = p.parse_args()
    extract(args.kampanja, args.ulazi, args.okruzenje)
