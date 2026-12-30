from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

from citracer.analysis.regime_clustering import (
    adjusted_rand_index,
    fit_fuzzy_c_means,
    fit_kmeans,
    normalized_mutual_information,
    project_fuzzy_memberships,
    standardize,
)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "run_regime_pilot.py"


def load_script():
    spec = importlib.util.spec_from_file_location("run_regime_pilot", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_fcm_and_kmeans_recover_two_separated_groups() -> None:
    values, _, _ = standardize(
        [[0.0, 0.0], [0.1, 0.2], [0.2, 0.1], [8.0, 8.0], [8.1, 8.2], [8.2, 8.1]]
    )

    fcm = fit_fuzzy_c_means(values, 2, seed=3)
    kmeans = fit_kmeans(values, 2, seed=3)

    assert adjusted_rand_index(fcm.labels, [0, 0, 0, 1, 1, 1]) == pytest.approx(1.0)
    assert adjusted_rand_index(kmeans.labels, [0, 0, 0, 1, 1, 1]) == pytest.approx(1.0)
    assert fcm.memberships is not None
    assert all(max(row) > 0.9 for row in fcm.memberships)


def test_normalized_mutual_information_is_label_permutation_invariant() -> None:
    assert normalized_mutual_information([0, 0, 1, 1], ["b", "b", "a", "a"]) == pytest.approx(1.0)


def test_fixed_center_projection_preserves_fuzzy_membership_semantics() -> None:
    memberships = project_fuzzy_memberships(
        [[0.1, 0.1], [9.9, 10.1]],
        [[0.0, 0.0], [10.0, 10.0]],
        fuzzifier=2.0,
    )

    assert sum(memberships[0]) == pytest.approx(1.0)
    assert sum(memberships[1]) == pytest.approx(1.0)
    assert memberships[0][0] > 0.99
    assert memberships[1][1] > 0.99


def test_repeat_stability_uses_total_variation_distance() -> None:
    module = load_script()

    assert module.total_variation([0.8, 0.2], [0.7, 0.3]) == pytest.approx(0.1)
    assert module.total_variation([1.0, 0.0], [0.0, 1.0]) == pytest.approx(1.0)
    assert normalized_mutual_information([0, 0, 1, 1], ["a", "b", "a", "b"]) == pytest.approx(0.0)


def test_default_profile_is_the_narrow_flow_materialization_signature() -> None:
    module = load_script()

    assert module.DEFAULT_FEATURES == (
        "region_to_gac_row_fraction",
        "region_to_gac_payload_bytes_per_input_row",
        "gac_fanin_to_final_rows_ratio",
        "peak_temp_bytes_per_input_row",
    )


def test_regime_pilot_writes_readable_state_and_prototype_outputs(tmp_path: Path) -> None:
    module = load_script()
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    feature_ids = list(module.DEFAULT_FEATURES)
    contracts = {
        feature_id: {
            "label": feature_id,
            "unit": "ratio",
            "transform": "identity",
        }
        for feature_id in feature_ids
    }
    (corpus / "corpus-summary.json").write_text(
        json.dumps({"candidate_regime_features": contracts}), encoding="utf-8"
    )
    states = []
    for index in range(12):
        base = 0.1 if index < 6 else 5.0
        states.append(
            {
                "state_id": f"state-{index}",
                "logical_question_id": f"question-{index % 3}",
                "query_variant_id": "variant",
                "required_state": "default",
                "mechanisms": "fdw",
                "candidate_regime_features": {
                    feature_id: {
                        "observed": 2,
                        "expected": 2,
                        "median": base + feature_index * 0.01 + index * 0.001,
                    }
                    for feature_index, feature_id in enumerate(feature_ids)
                },
            }
        )
    (corpus / "corpus-account-index.jsonl").write_text(
        "".join(json.dumps(state) + "\n" for state in states), encoding="utf-8"
    )

    summary = module.run_regime_pilot(
        corpus,
        tmp_path / "output",
        feature_ids=feature_ids,
        cluster_counts=(2, 3),
        seed_count=3,
        selected_cluster_count=2,
        group_holdout_field="logical_question_id",
        audit_feature_ablation=True,
    )

    assert summary["included_state_count"] == 12
    assert summary["selected_fcm"]["cluster_count"] in {2, 3}
    assert summary["selection_policy"] == "fixed_by_research_question"
    assert summary["interpretation"].startswith(
        "The cluster count is fixed by the stated research question."
    )
    assert summary["group_holdout_audit"]["projected_state_count"] == 12
    assert (
        summary["group_holdout_audit"]["scaling_fit_scope"]
        == "training_groups_only_per_fold"
    )
    assert summary["feature_ablation_audit"]["state_count"] == 12
    assert len(summary["feature_ablation_audit"]["runs"]) == len(feature_ids)
    assert (tmp_path / "output" / "regime-feature-matrix.csv").is_file()
    assert (tmp_path / "output" / "regime-memberships.csv").is_file()
    assert (tmp_path / "output" / "regime-group-holdout.csv").is_file()
    assert (tmp_path / "output" / "regime-feature-ablation.csv").is_file()
    prototypes = json.loads(
        (tmp_path / "output" / "regime-prototypes.json").read_text(encoding="utf-8")
    )
    assert len(prototypes["prototypes"]) == summary["selected_fcm"]["cluster_count"]
