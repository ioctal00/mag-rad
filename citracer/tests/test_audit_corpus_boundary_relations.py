from __future__ import annotations

import csv
import gzip
import importlib.util
import json
from pathlib import Path


MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "audit_corpus_boundary_relations.py"
SPEC = importlib.util.spec_from_file_location("audit_corpus_boundary_relations", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def test_audit_rejects_duplicate_boundary_relation_ref(tmp_path: Path) -> None:
    trace = tmp_path / "trace.json.gz"
    document = {"canonical_trace": {"relation_evidence": [
        {"relation": "dispatches_to", "relation_ref": "edge:1"},
        {"relation": "dispatches_to", "relation_ref": "edge:1"},
    ]}}
    with gzip.open(trace, "wt", encoding="utf-8") as handle:
        json.dump(document, handle)
    with (tmp_path / "corpus-captures.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["capture_id", "distributed_trace_eligible", "trace_document_ref"],
            lineterminator="\n",
        )
        writer.writeheader()
        writer.writerow({
            "capture_id": "capture-1", "distributed_trace_eligible": "1",
            "trace_document_ref": "trace.json.gz",
        })

    result = MODULE.audit(tmp_path)

    assert result["valid"] is False
    assert result["duplicate_boundary_relation_document_count"] == 1
