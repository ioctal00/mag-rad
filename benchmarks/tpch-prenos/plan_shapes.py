"""Diagnostic EXPLAIN without execution after the measured panel."""

from collections import Counter
import json
from common import D, GAC, SETTINGS, assert_lock, mark, read, sha, sql, write


def run():
    assert_lock()
    if not (D / "checkpoint/main.json").exists():
        raise RuntimeError("Wait for collection")
    base = D / "plan-shapes"
    base.mkdir(exist_ok=True)
    summary = []
    withheld = {read(p)["question"] for p in (D / "incidents").glob("*/decision.json")}
    for q in range(1, 23):
        if q in withheld:
            continue
        for place in ("global", "reference"):
            text = (D / "sql/main" / place / f"q{q:02}.sql").read_text()
            dest = base / f"q{q:02}-{place}.json"
            if not dest.exists():
                gucs = " ".join(f"SET LOCAL {k}='{v}';" for k, v in SETTINGS.items())
                out = sql(
                    GAC,
                    f"BEGIN READ ONLY; SET LOCAL statement_timeout='30s'; {gucs} EXPLAIN (VERBOSE, FORMAT JSON) {text} COMMIT;",
                    timeout=42,
                )
                write(dest, json.loads(out))
            root = read(dest)[0]["Plan"]
            types = Counter()
            foreign = []
            subplans = []

            def walk(node, ancestors):
                types[node["Node Type"]] += 1
                if "Subplan Name" in node:
                    subplans.append(node["Subplan Name"])
                if node.get("Node Type") == "Foreign Scan":
                    foreign.append(
                        {
                            "relation": node.get("Relation Name"),
                            "rows_estimate": node.get("Plan Rows"),
                            "ancestors": ancestors,
                            "remote_sql": node.get("Remote SQL", ""),
                        }
                    )
                for child in node.get("Plans", []):
                    walk(child, [*ancestors, node["Node Type"]])

            walk(root, [])
            summary.append(
                dict(
                    q=q,
                    place=place,
                    root=root["Node Type"],
                    operators=dict(types),
                    foreign=foreign,
                    subplans=subplans,
                    plan_sha256=sha(dest),
                )
            )
    write(base / "index.json", summary)
    mark("plan-shapes", {"plans": len(summary), "sha256": sha(base / "index.json")})


if __name__ == "__main__":
    run()
