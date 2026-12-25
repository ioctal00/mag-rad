#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from itertools import combinations, permutations
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "src"))

from citracer.analysis.regime_clustering import (  # noqa: E402
    ClusterFit,
    adjusted_rand_index,
    fit_fuzzy_c_means,
    fit_kmeans,
    fuzzy_partition_coefficient,
    fuzzy_partition_entropy,
    mean_pairwise_ari,
    normalized_mutual_information,
    project_fuzzy_memberships,
    silhouette_score,
    squared_distance,
    standardize,
    xie_beni_index,
)
from citracer.analysis.regime_features import extract_candidate_regime_features  # noqa: E402

FLOW_MATERIALIZATION_FEATURES = (
    "region_to_gac_row_fraction",
    "region_to_gac_payload_bytes_per_input_row",
    "gac_fanin_to_final_rows_ratio",
    "peak_temp_bytes_per_input_row",
)

DEFAULT_FEATURES = FLOW_MATERIALIZATION_FEATURES


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run a compact FCM and K-means pilot over state-level Citracer accounts."
    )
    parser.add_argument("corpus", type=Path)
    parser.add_argument("--output-dir", type=Path)
    parser.add_argument("--clusters", default="2,3,4,5,6")
    parser.add_argument("--seeds", type=int, default=10)
    parser.add_argument("--fuzzifier", type=float, default=2.0)
    parser.add_argument("--features", default=",".join(DEFAULT_FEATURES))
    parser.add_argument(
        "--selected-clusters",
        type=int,
        help="Use a research-question-defined cluster count instead of Xie-Beni selection.",
    )
    parser.add_argument(
        "--group-holdout-field",
        choices=("logical_question_id", "query_variant_id", "campaign_id"),
        help="Audit model robustness by leaving out one metadata group at a time.",
    )
    parser.add_argument(
        "--audit-repeats",
        action="store_true",
        help=(
            "Project each retained capture onto the selected state-level FCM model "
            "and compare within-state drift with declared before/after movement."
        ),
    )
    parser.add_argument(
        "--audit-feature-ablation",
        action="store_true",
        help=(
            "Refit the selected FCM model after omitting each coordinate in turn. "
            "This is a projection-sensitivity audit, not model selection."
        ),
    )
    args = parser.parse_args()

    cluster_counts = [int(value) for value in args.clusters.split(",") if value]
    feature_ids = [value for value in args.features.split(",") if value]
    output_dir = (args.output_dir or args.corpus / "regime-pilot").resolve()
    summary = run_regime_pilot(
        args.corpus.resolve(),
        output_dir,
        feature_ids=feature_ids,
        cluster_counts=cluster_counts,
        seed_count=args.seeds,
        fuzzifier=args.fuzzifier,
        audit_repeats=args.audit_repeats,
        audit_feature_ablation=args.audit_feature_ablation,
        selected_cluster_count=args.selected_clusters,
        group_holdout_field=args.group_holdout_field,
    )
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


def run_regime_pilot(
    corpus: Path,
    output_dir: Path,
    *,
    feature_ids: Sequence[str] = DEFAULT_FEATURES,
    cluster_counts: Sequence[int] = (2, 3, 4, 5, 6),
    seed_count: int = 10,
    fuzzifier: float = 2.0,
    audit_repeats: bool = False,
    audit_feature_ablation: bool = False,
    selected_cluster_count: int | None = None,
    group_holdout_field: str | None = None,
) -> dict[str, Any]:
    if seed_count < 2:
        raise ValueError("seed_count must be at least two for a stability audit")
    corpus_summary = read_json(corpus / "corpus-summary.json")
    contracts = corpus_summary.get("candidate_regime_features") or {}
    missing_contracts = [feature for feature in feature_ids if feature not in contracts]
    if missing_contracts:
        raise ValueError(f"unknown regime features: {', '.join(missing_contracts)}")
    states = read_jsonl(corpus / "corpus-account-index.jsonl")
    matrix_rows, exclusions = build_feature_matrix(states, feature_ids, contracts)
    transformed = [row["transformed_values"] for row in matrix_rows]
    standardized, centers, scales = standardize(transformed)

    evaluations = []
    fcm_fits: dict[int, ClusterFit] = {}
    kmeans_fits: dict[int, ClusterFit] = {}
    for cluster_count in cluster_counts:
        fcm_runs = [
            fit_fuzzy_c_means(
                standardized,
                cluster_count,
                fuzzifier=fuzzifier,
                seed=seed,
            )
            for seed in range(seed_count)
        ]
        kmeans_runs = [
            fit_kmeans(standardized, cluster_count, seed=seed) for seed in range(seed_count)
        ]
        fcm_fit = min(fcm_runs, key=lambda item: item.objective)
        kmeans_fit = min(kmeans_runs, key=lambda item: item.objective)
        fcm_fits[cluster_count] = fcm_fit
        kmeans_fits[cluster_count] = kmeans_fit
        assert fcm_fit.memberships is not None
        evaluations.append(
            {
                "algorithm": "FCM",
                "cluster_count": cluster_count,
                "fuzzifier": fuzzifier,
                "run_count": seed_count,
                "objective": fcm_fit.objective,
                "xie_beni": xie_beni_index(fcm_fit, len(standardized)),
                "silhouette": silhouette_score(standardized, fcm_fit.labels),
                "partition_coefficient": fuzzy_partition_coefficient(fcm_fit.memberships),
                "partition_entropy": fuzzy_partition_entropy(fcm_fit.memberships),
                "mean_pairwise_seed_ari": mean_pairwise_ari([fit.labels for fit in fcm_runs]),
                "cluster_sizes": cluster_sizes(fcm_fit.labels, cluster_count),
            }
        )
        evaluations.append(
            {
                "algorithm": "KMeans",
                "cluster_count": cluster_count,
                "fuzzifier": None,
                "run_count": seed_count,
                "objective": kmeans_fit.objective,
                "xie_beni": None,
                "silhouette": silhouette_score(standardized, kmeans_fit.labels),
                "partition_coefficient": None,
                "partition_entropy": None,
                "mean_pairwise_seed_ari": mean_pairwise_ari([fit.labels for fit in kmeans_runs]),
                "cluster_sizes": cluster_sizes(kmeans_fit.labels, cluster_count),
            }
        )

    fcm_rows = [row for row in evaluations if row["algorithm"] == "FCM"]
    kmeans_rows = [row for row in evaluations if row["algorithm"] == "KMeans"]
    if selected_cluster_count is not None:
        if selected_cluster_count not in fcm_fits:
            raise ValueError("selected cluster count must be included in --clusters")
        selected_fcm_evaluation = next(
            row for row in fcm_rows if row["cluster_count"] == selected_cluster_count
        )
        selection_policy = "fixed_by_research_question"
    else:
        selected_fcm_evaluation = min(
            (row for row in fcm_rows if row["xie_beni"] is not None),
            key=lambda row: row["xie_beni"],
        )
        selection_policy = "minimum_xie_beni"
    selected_kmeans_evaluation = max(kmeans_rows, key=lambda row: row["silhouette"])
    selected_count = int(selected_fcm_evaluation["cluster_count"])
    selected_fcm = fcm_fits[selected_count]
    selected_kmeans_same_count = kmeans_fits[selected_count]
    assert selected_fcm.memberships is not None

    membership_rows = build_membership_rows(matrix_rows, selected_fcm)
    prototypes = build_prototypes(
        matrix_rows,
        selected_fcm,
        feature_ids,
        contracts,
        centers,
        scales,
    )
    metadata_labels = {
        "logical_question_id": [row["logical_question_id"] for row in matrix_rows],
        "query_variant_id": [row["query_variant_id"] for row in matrix_rows],
        "mechanisms": [row["mechanisms"] for row in matrix_rows],
        "required_state": [row["required_state"] for row in matrix_rows],
    }
    associations = {
        key: normalized_mutual_information(selected_fcm.labels, values)
        for key, values in metadata_labels.items()
    }

    output_dir.mkdir(parents=True, exist_ok=True)
    write_csv(
        output_dir / "regime-feature-matrix.csv",
        [feature_matrix_output(row, feature_ids) for row in matrix_rows],
    )
    write_csv(
        output_dir / "regime-model-evaluation.csv",
        [
            {
                **row,
                "cluster_sizes": "|".join(map(str, row["cluster_sizes"])),
            }
            for row in evaluations
        ],
    )
    write_csv(output_dir / "regime-memberships.csv", membership_rows)
    write_json(output_dir / "regime-prototypes.json", {"prototypes": prototypes})
    repeat_audit = None
    if audit_repeats:
        repeat_audit = audit_capture_repeats(
            corpus,
            output_dir,
            matrix_rows=matrix_rows,
            fit=selected_fcm,
            feature_ids=feature_ids,
            contracts=contracts,
            transformed_centers=centers,
            transformed_scales=scales,
            fuzzifier=fuzzifier,
        )
    group_holdout = None
    if group_holdout_field:
        group_holdout = audit_group_holdout(
            output_dir,
            matrix_rows=matrix_rows,
            transformed_values=transformed,
            full_fit=selected_fcm,
            global_centers=centers,
            global_scales=scales,
            cluster_count=selected_count,
            fuzzifier=fuzzifier,
            seed_count=seed_count,
            group_field=group_holdout_field,
        )
    feature_ablation = None
    if audit_feature_ablation:
        feature_ablation = audit_feature_ablation_sensitivity(
            output_dir,
            matrix_rows=matrix_rows,
            transformed_values=transformed,
            full_fit=selected_fcm,
            feature_ids=feature_ids,
            cluster_count=selected_count,
            fuzzifier=fuzzifier,
            seed_count=seed_count,
        )
    summary = {
        "schema": "citracer-regime-pilot",
        "state_count": len(states),
        "included_state_count": len(matrix_rows),
        "excluded_state_count": len(states) - len(matrix_rows),
        "exclusions_by_feature": exclusions,
        "features": [
            {
                "feature_id": feature_id,
                "label": contracts[feature_id].get("label"),
                "unit": contracts[feature_id].get("unit"),
                "transform": contracts[feature_id].get("transform"),
                "transformed_center": centers[index],
                "transformed_scale": scales[index],
            }
            for index, feature_id in enumerate(feature_ids)
        ],
        "cluster_counts": list(cluster_counts),
        "seed_count": seed_count,
        "selection_policy": selection_policy,
        "selected_fcm": selected_fcm_evaluation,
        "selected_kmeans": selected_kmeans_evaluation,
        "selected_count_fcm_kmeans_ari": adjusted_rand_index(
            selected_fcm.labels, selected_kmeans_same_count.labels
        ),
        "selected_fcm_metadata_nmi": associations,
        "membership_summary": membership_summary(selected_fcm.memberships),
        "repeat_stability_audit": repeat_audit,
        "group_holdout_audit": group_holdout,
        "feature_ablation_audit": feature_ablation,
        "interpretation": (
            (
                "The cluster count is fixed by the stated research question. "
                if selection_policy == "fixed_by_research_question"
                else "Xie-Beni selects the reported FCM candidate. "
            )
            + "Silhouette uses each FCM state's dominant hard label and therefore "
            "checks the induced partition, not the information content of fuzzy "
            "memberships. K-means is a descriptive check over the same matrix. "
            "Categorical execution mechanisms remain context rather than Euclidean "
            "coordinates. This pilot does not name causal regimes or turn membership "
            "into a performance verdict."
        ),
        "files": {
            "feature_matrix": "regime-feature-matrix.csv",
            "model_evaluation": "regime-model-evaluation.csv",
            "memberships": "regime-memberships.csv",
            "prototypes": "regime-prototypes.json",
            **(
                {
                    "capture_projections": "regime-capture-projections.csv",
                    "repeat_stability": "regime-repeat-stability.csv",
                    "transition_movements": "regime-transition-movements.csv",
                }
                if repeat_audit
                else {}
            ),
            **({"group_holdout": "regime-group-holdout.csv"} if group_holdout else {}),
            **(
                {"feature_ablation": "regime-feature-ablation.csv"}
                if feature_ablation
                else {}
            ),
        },
    }
    write_json(output_dir / "regime-pilot-summary.json", summary)
    return summary


def audit_feature_ablation_sensitivity(
    output_dir: Path,
    *,
    matrix_rows: Sequence[Mapping[str, Any]],
    transformed_values: Sequence[Sequence[float]],
    full_fit: ClusterFit,
    feature_ids: Sequence[str],
    cluster_count: int,
    fuzzifier: float,
    seed_count: int,
) -> dict[str, Any]:
    """Refit after dropping one coordinate while retaining the same complete cases."""
    if len(feature_ids) < 2:
        raise ValueError("feature ablation requires at least two coordinates")
    assert full_fit.memberships is not None
    rows = []
    for omitted_index, omitted_feature in enumerate(feature_ids):
        reduced = [
            [value for index, value in enumerate(row) if index != omitted_index]
            for row in transformed_values
        ]
        standardized, _, _ = standardize(reduced)
        fits = [
            fit_fuzzy_c_means(
                standardized,
                cluster_count,
                fuzzifier=fuzzifier,
                seed=seed,
            )
            for seed in range(seed_count)
        ]
        fit = min(fits, key=lambda item: item.objective)
        assert fit.memberships is not None
        alignment = min(
            permutations(range(cluster_count)),
            key=lambda permutation: sum(
                permutation[reference] != candidate
                for reference, candidate in zip(
                    full_fit.labels, fit.labels, strict=True
                )
            ),
        )
        aligned_memberships = [
            [memberships[alignment[index]] for index in range(cluster_count)]
            for memberships in fit.memberships
        ]
        aligned_labels = [
            max(range(cluster_count), key=memberships.__getitem__)
            for memberships in aligned_memberships
        ]
        tvds = sorted(
            total_variation(reference, candidate)
            for reference, candidate in zip(
                full_fit.memberships, aligned_memberships, strict=True
            )
        )
        agreement = sum(
            reference == candidate
            for reference, candidate in zip(
                full_fit.labels, aligned_labels, strict=True
            )
        ) / len(matrix_rows)
        rows.append(
            {
                "omitted_feature": omitted_feature,
                "retained_feature_count": len(feature_ids) - 1,
                "state_count": len(matrix_rows),
                "hard_prototype_agreement_fraction": agreement,
                "adjusted_rand_index": adjusted_rand_index(
                    full_fit.labels, fit.labels
                ),
                "membership_tvd_median": quantile(tvds, 0.5),
                "membership_tvd_p90": quantile(tvds, 0.9),
                "membership_tvd_max": max(tvds),
                "silhouette_of_dominant_partition": silhouette_score(
                    standardized, fit.labels
                ),
                "partition_coefficient": fuzzy_partition_coefficient(
                    fit.memberships
                ),
                "mean_pairwise_seed_ari": mean_pairwise_ari(
                    [candidate.labels for candidate in fits]
                ),
            }
        )
    write_csv(output_dir / "regime-feature-ablation.csv", rows)
    return {
        "state_count": len(matrix_rows),
        "coordinate_count": len(feature_ids),
        "runs": rows,
        "minimum_hard_prototype_agreement_fraction": min(
            row["hard_prototype_agreement_fraction"] for row in rows
        ),
        "minimum_adjusted_rand_index": min(
            row["adjusted_rand_index"] for row in rows
        ),
        "interpretation": (
            "Each run retains the full model's complete-case states and refits "
            "scaling and FCM after omitting one coordinate. Agreement and membership "
            "TVD measure sensitivity to coordinate choice; they are not predictive "
            "accuracy or evidence that the retained coordinates are independent."
        ),
    }


def audit_group_holdout(
    output_dir: Path,
    *,
    matrix_rows: Sequence[Mapping[str, Any]],
    transformed_values: Sequence[Sequence[float]],
    full_fit: ClusterFit,
    global_centers: Sequence[float],
    global_scales: Sequence[float],
    cluster_count: int,
    fuzzifier: float,
    seed_count: int,
    group_field: str,
) -> dict[str, Any]:
    """Refit without each metadata group and compare held-out projections."""
    assert full_fit.memberships is not None
    groups = sorted({str(row.get(group_field) or "") for row in matrix_rows})
    if len(groups) < 2:
        raise ValueError(f"group holdout requires at least two {group_field} values")
    output_rows = []
    all_reference_labels = []
    all_projected_labels = []
    all_tvds = []
    for group in groups:
        train_indexes = [
            index
            for index, row in enumerate(matrix_rows)
            if str(row.get(group_field) or "") != group
        ]
        test_indexes = [
            index
            for index, row in enumerate(matrix_rows)
            if str(row.get(group_field) or "") == group
        ]
        train_values = [transformed_values[index] for index in train_indexes]
        train_standardized, train_centers, train_scales = standardize(train_values)
        fits = [
            fit_fuzzy_c_means(
                train_standardized,
                cluster_count,
                fuzzifier=fuzzifier,
                seed=seed,
            )
            for seed in range(seed_count)
        ]
        fit = min(fits, key=lambda item: item.objective)
        fit_centers_in_global_space = []
        for center in fit.centers:
            transformed_center = [
                coordinate * train_scales[index] + train_centers[index]
                for index, coordinate in enumerate(center)
            ]
            fit_centers_in_global_space.append(
                [
                    (value - global_centers[index]) / global_scales[index]
                    for index, value in enumerate(transformed_center)
                ]
            )
        alignment = min(
            permutations(range(cluster_count)),
            key=lambda permutation: sum(
                squared_distance(
                    fit_centers_in_global_space[permutation[full_cluster]],
                    full_fit.centers[full_cluster],
                )
                for full_cluster in range(cluster_count)
            ),
        )
        test_standardized = [
            [
                (transformed_values[row_index][column] - train_centers[column])
                / train_scales[column]
                for column in range(len(train_centers))
            ]
            for row_index in test_indexes
        ]
        projected = project_fuzzy_memberships(
            test_standardized,
            fit.centers,
            fuzzifier=fuzzifier,
        )
        group_reference_labels = []
        group_projected_labels = []
        group_tvds = []
        for row_index, memberships in zip(test_indexes, projected, strict=True):
            aligned = [memberships[alignment[index]] for index in range(cluster_count)]
            reference = full_fit.memberships[row_index]
            reference_label = max(range(cluster_count), key=reference.__getitem__)
            projected_label = max(range(cluster_count), key=aligned.__getitem__)
            group_reference_labels.append(reference_label)
            group_projected_labels.append(projected_label)
            group_tvds.append(total_variation(reference, aligned))
        agreements = sum(
            reference == projected
            for reference, projected in zip(
                group_reference_labels, group_projected_labels, strict=True
            )
        )
        all_reference_labels.extend(group_reference_labels)
        all_projected_labels.extend(group_projected_labels)
        all_tvds.extend(group_tvds)
        output_rows.append(
            {
                "group_field": group_field,
                "held_out_group": group,
                "held_out_state_count": len(test_indexes),
                "hard_prototype_agreement_fraction": agreements / len(test_indexes),
                "membership_tvd_median": quantile(sorted(group_tvds), 0.5),
                "membership_tvd_max": max(group_tvds),
                "training_seed_ari": mean_pairwise_ari([candidate.labels for candidate in fits]),
            }
        )
    sorted_tvds = sorted(all_tvds)
    agreement = sum(
        reference == projected
        for reference, projected in zip(all_reference_labels, all_projected_labels, strict=True)
    ) / len(all_reference_labels)
    summary = {
        "group_field": group_field,
        "group_count": len(groups),
        "scaling_fit_scope": "training_groups_only_per_fold",
        "projected_state_count": len(all_reference_labels),
        "hard_prototype_agreement_fraction": agreement,
        "adjusted_rand_index": adjusted_rand_index(all_reference_labels, all_projected_labels),
        "membership_tvd_median": quantile(sorted_tvds, 0.5),
        "membership_tvd_p90": quantile(sorted_tvds, 0.9),
        "membership_tvd_max": max(sorted_tvds),
        "interpretation": (
            "Each fold refits scaling and FCM centers without one metadata group. "
            "Held-out projections are aligned to the full-model centers. Agreement "
            "measures descriptive robustness, not predictive accuracy on an external "
            "workload population."
        ),
    }
    write_csv(output_dir / "regime-group-holdout.csv", output_rows)
    return summary


def audit_capture_repeats(
    corpus: Path,
    output_dir: Path,
    *,
    matrix_rows: Sequence[Mapping[str, Any]],
    fit: ClusterFit,
    feature_ids: Sequence[str],
    contracts: Mapping[str, Mapping[str, Any]],
    transformed_centers: Sequence[float],
    transformed_scales: Sequence[float],
    fuzzifier: float,
) -> dict[str, Any]:
    """Measure repeat drift against fixed state-level prototypes.

    State medians remain the model samples. Individual captures are projections used
    only to estimate measurement/runtime noise around each state.
    """
    assert fit.memberships is not None
    state_index = {str(row["state_id"]): row for row in matrix_rows}
    state_memberships = {
        str(row["state_id"]): memberships
        for row, memberships in zip(matrix_rows, fit.memberships, strict=True)
    }
    capture_rows = read_csv(corpus / "corpus-captures.csv")
    projections = []
    exclusions = Counter()
    for capture in capture_rows:
        state_id = str(capture.get("state_id") or "")
        if state_id not in state_index:
            exclusions["state_not_in_model"] += 1
            continue
        if str(capture.get("trace_document_present") or "") not in {"1", "true", "True"}:
            exclusions["trace_document_missing"] += 1
            continue
        trace_ref = str(capture.get("trace_document_ref") or "")
        if not trace_ref:
            exclusions["trace_reference_missing"] += 1
            continue
        trace_path = (corpus / trace_ref).resolve()
        try:
            document = read_trace_document(trace_path)
            extracted = {
                str(item.get("feature_id")): item
                for item in extract_candidate_regime_features(document)
            }
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            exclusions[f"trace_read_error:{type(exc).__name__}"] += 1
            continue
        raw_values = []
        missing = []
        for feature_id in feature_ids:
            item = extracted.get(feature_id) or {}
            value = item.get("value")
            if (
                item.get("availability") != "observed"
                or not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(float(value))
            ):
                missing.append(feature_id)
            else:
                raw_values.append(float(value))
        if missing:
            exclusions.update(f"feature_unavailable:{feature_id}" for feature_id in missing)
            continue
        transformed = [
            transform(value, str(contracts[feature_id].get("transform") or "identity"))
            for feature_id, value in zip(feature_ids, raw_values, strict=True)
        ]
        standardized = [
            (value - transformed_centers[index]) / transformed_scales[index]
            for index, value in enumerate(transformed)
        ]
        memberships = project_fuzzy_memberships([standardized], fit.centers, fuzzifier=fuzzifier)[0]
        ordered = sorted(memberships, reverse=True)
        prototype = max(range(len(memberships)), key=memberships.__getitem__)
        projection = {
            "capture_id": capture.get("capture_id"),
            "state_id": state_id,
            "repetition": capture.get("repetition"),
            "run_id": capture.get("run_id"),
            "prototype": f"prototype-{prototype + 1}",
            "top_membership": ordered[0],
            "membership_margin": ordered[0] - ordered[1],
            "standardized_values": standardized,
            "memberships": memberships,
        }
        projection.update(
            {feature_id: value for feature_id, value in zip(feature_ids, raw_values, strict=True)}
        )
        projection.update(
            {f"prototype_{index + 1}_membership": value for index, value in enumerate(memberships)}
        )
        projections.append(projection)

    by_state: dict[str, list[dict[str, Any]]] = {}
    for projection in projections:
        by_state.setdefault(str(projection["state_id"]), []).append(projection)
    stability_rows = []
    repeat_tvds = []
    for state_id, rows in sorted(by_state.items()):
        if len(rows) < 2:
            continue
        pairs = list(combinations(rows, 2))
        tvds = [total_variation(left["memberships"], right["memberships"]) for left, right in pairs]
        distances = [
            euclidean_distance(left["standardized_values"], right["standardized_values"])
            for left, right in pairs
        ]
        agreements = [left["prototype"] == right["prototype"] for left, right in pairs]
        repeat_tvds.extend(tvds)
        state = state_index[state_id]
        stability_rows.append(
            {
                "state_id": state_id,
                "logical_question_id": state.get("logical_question_id"),
                "query_variant_id": state.get("query_variant_id"),
                "mechanisms": state.get("mechanisms"),
                "capture_count": len(rows),
                "pair_count": len(pairs),
                "hard_prototype_agreement_fraction": sum(agreements) / len(agreements),
                "membership_tvd_mean": sum(tvds) / len(tvds),
                "membership_tvd_max": max(tvds),
                "standardized_feature_distance_mean": sum(distances) / len(distances),
                "standardized_feature_distance_max": max(distances),
            }
        )

    sorted_tvds = sorted(repeat_tvds)
    repeat_reference = {
        "pair_count": len(sorted_tvds),
        "membership_tvd_median": quantile(sorted_tvds, 0.5) if sorted_tvds else None,
        "membership_tvd_p90": quantile(sorted_tvds, 0.9) if sorted_tvds else None,
        "membership_tvd_p95": quantile(sorted_tvds, 0.95) if sorted_tvds else None,
        "membership_tvd_max": max(sorted_tvds) if sorted_tvds else None,
        "hard_prototype_agreement_fraction": (
            sum(
                row["hard_prototype_agreement_fraction"] * row["pair_count"]
                for row in stability_rows
            )
            / len(sorted_tvds)
            if sorted_tvds
            else None
        ),
    }
    transition_rows = build_transition_movements(
        corpus,
        state_memberships=state_memberships,
        repeat_reference=repeat_reference,
    )
    transition_tvds = sorted(float(row["membership_tvd"]) for row in transition_rows)
    p95 = repeat_reference["membership_tvd_p95"]
    summary = {
        "capture_count": len(capture_rows),
        "projected_capture_count": len(projections),
        "excluded_capture_count": len(capture_rows) - len(projections),
        "exclusions": dict(sorted(exclusions.items())),
        "states_with_repeat_projection": len(stability_rows),
        "repeat_reference": repeat_reference,
        "transition_count": len(transition_rows),
        "transition_membership_tvd_median": (
            quantile(transition_tvds, 0.5) if transition_tvds else None
        ),
        "transition_membership_tvd_p90": (
            quantile(transition_tvds, 0.9) if transition_tvds else None
        ),
        "transitions_above_repeat_p95": (
            sum(float(row["membership_tvd"]) > float(p95) for row in transition_rows)
            if p95 is not None
            else None
        ),
        "interpretation": (
            "Repeat projections estimate within-state membership drift around a model "
            "trained only on state medians. Transition distances are descriptive and are "
            "compared with this empirical repeat reference; they are not significance tests."
        ),
    }
    write_csv(
        output_dir / "regime-capture-projections.csv",
        [
            {
                key: value
                for key, value in row.items()
                if key not in {"standardized_values", "memberships"}
            }
            for row in projections
        ],
    )
    write_csv(output_dir / "regime-repeat-stability.csv", stability_rows)
    write_csv(output_dir / "regime-transition-movements.csv", transition_rows)
    return summary


def build_transition_movements(
    corpus: Path,
    *,
    state_memberships: Mapping[str, Sequence[float]],
    repeat_reference: Mapping[str, Any],
) -> list[dict[str, Any]]:
    path = corpus / "corpus-cohort-diffs.jsonl"
    if not path.is_file():
        return []
    p95 = repeat_reference.get("membership_tvd_p95")
    rows = []
    for comparison in read_jsonl(path):
        before_id = str(comparison.get("before_state_id") or "")
        after_id = str(comparison.get("after_state_id") or "")
        before = state_memberships.get(before_id)
        after = state_memberships.get(after_id)
        if before is None or after is None:
            continue
        distance = total_variation(before, after)
        action = comparison.get("declared_action")
        action = action if isinstance(action, Mapping) else {}
        review = comparison.get("change_review_summary")
        review = review if isinstance(review, Mapping) else {}
        rows.append(
            {
                "comparison_id": comparison.get("comparison_id"),
                "logical_question_id": comparison.get("logical_question_id"),
                "declared_action": action.get("action_id") or action.get("label"),
                "before_state_id": before_id,
                "after_state_id": after_id,
                "morphology_changed": bool(comparison.get("morphology_changed")),
                "membership_tvd": distance,
                "above_repeat_p95": distance > float(p95) if p95 is not None else None,
                "repeat_supported_physical_changes": review.get(
                    "repeat_supported_physical_changes", 0
                ),
                "physical_changes_with_observed_variation": review.get(
                    "physical_changes_with_observed_variation", 0
                ),
                "timing_and_scheduling_context": review.get("timing_and_scheduling_context", 0),
            }
        )
    return sorted(rows, key=lambda row: float(row["membership_tvd"]), reverse=True)


def total_variation(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right):
        raise ValueError("membership vectors must have equal length")
    return 0.5 * sum(abs(a - b) for a, b in zip(left, right, strict=True))


def euclidean_distance(left: Sequence[float], right: Sequence[float]) -> float:
    if len(left) != len(right):
        raise ValueError("vectors must have equal length")
    return math.sqrt(sum((a - b) ** 2 for a, b in zip(left, right, strict=True)))


def read_trace_document(path: Path) -> dict[str, Any]:
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as handle:
        value = json.load(handle)
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object in {path}")
    return value


def read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def build_feature_matrix(
    states: Sequence[Mapping[str, Any]],
    feature_ids: Sequence[str],
    contracts: Mapping[str, Mapping[str, Any]],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    rows = []
    exclusions = Counter()
    for state in states:
        summaries = state.get("candidate_regime_features") or {}
        raw_values = []
        missing = []
        for feature_id in feature_ids:
            summary = summaries.get(feature_id) or {}
            value = summary.get("median")
            if (
                summary.get("observed") != summary.get("expected")
                or not isinstance(value, (int, float))
                or isinstance(value, bool)
                or not math.isfinite(float(value))
            ):
                missing.append(feature_id)
            else:
                raw_values.append(float(value))
        if missing:
            exclusions.update(missing)
            continue
        transformed_values = [
            transform(value, str(contracts[feature_id].get("transform") or "identity"))
            for feature_id, value in zip(feature_ids, raw_values, strict=True)
        ]
        rows.append(
            {
                "state_id": str(state.get("state_id") or ""),
                "campaign_id": str(state.get("campaign_id") or ""),
                "execution_id": str(state.get("execution_id") or ""),
                "logical_question_id": str(state.get("logical_question_id") or ""),
                "query_variant_id": str(state.get("query_variant_id") or ""),
                "required_state": str(state.get("required_state") or ""),
                "mechanisms": str(state.get("mechanisms") or ""),
                "raw_values": raw_values,
                "transformed_values": transformed_values,
            }
        )
    return rows, dict(sorted(exclusions.items()))


def build_membership_rows(
    matrix_rows: Sequence[Mapping[str, Any]], fit: ClusterFit
) -> list[dict[str, Any]]:
    assert fit.memberships is not None
    rows = []
    for state, memberships in zip(matrix_rows, fit.memberships, strict=True):
        ordered = sorted(memberships, reverse=True)
        row = {
            "state_id": state["state_id"],
            "logical_question_id": state["logical_question_id"],
            "query_variant_id": state["query_variant_id"],
            "mechanisms": state["mechanisms"],
            "prototype": f"prototype-{fit.labels[len(rows)] + 1}",
            "top_membership": ordered[0],
            "membership_margin": ordered[0] - ordered[1],
        }
        row.update(
            {f"prototype_{index + 1}_membership": value for index, value in enumerate(memberships)}
        )
        rows.append(row)
    return rows


def build_prototypes(
    matrix_rows: Sequence[Mapping[str, Any]],
    fit: ClusterFit,
    feature_ids: Sequence[str],
    contracts: Mapping[str, Mapping[str, Any]],
    centers: Sequence[float],
    scales: Sequence[float],
) -> list[dict[str, Any]]:
    prototypes = []
    for cluster, standardized_center in enumerate(fit.centers):
        member_indexes = [index for index, label in enumerate(fit.labels) if label == cluster]
        raw_center = []
        for index, coordinate in enumerate(standardized_center):
            transformed = coordinate * scales[index] + centers[index]
            raw_center.append(
                inverse_transform(
                    transformed,
                    str(contracts[feature_ids[index]].get("transform") or "identity"),
                )
            )
        dominant = sorted(
            zip(feature_ids, standardized_center, strict=True),
            key=lambda item: abs(item[1]),
            reverse=True,
        )[:3]
        prototypes.append(
            {
                "prototype_id": f"prototype-{cluster + 1}",
                "hard_member_count": len(member_indexes),
                "feature_centers": {
                    feature_id: raw_center[index] for index, feature_id in enumerate(feature_ids)
                },
                "dominant_standardized_coordinates": [
                    {"feature_id": feature_id, "value": value} for feature_id, value in dominant
                ],
                "top_logical_questions": top_values(
                    [matrix_rows[index]["logical_question_id"] for index in member_indexes]
                ),
                "top_query_variants": top_values(
                    [matrix_rows[index]["query_variant_id"] for index in member_indexes]
                ),
                "top_mechanisms": top_values(
                    [matrix_rows[index]["mechanisms"] for index in member_indexes]
                ),
            }
        )
    return prototypes


def feature_matrix_output(row: Mapping[str, Any], feature_ids: Sequence[str]) -> dict[str, Any]:
    result = {
        key: row[key]
        for key in (
            "state_id",
            "campaign_id",
            "execution_id",
            "logical_question_id",
            "query_variant_id",
            "required_state",
            "mechanisms",
        )
    }
    result.update(
        {
            feature_id: value
            for feature_id, value in zip(feature_ids, row["raw_values"], strict=True)
        }
    )
    return result


def membership_summary(memberships: Sequence[Sequence[float]]) -> dict[str, float]:
    tops = sorted(max(row) for row in memberships)
    margins = sorted(
        sorted(row, reverse=True)[0] - sorted(row, reverse=True)[1] for row in memberships
    )
    return {
        "top_membership_median": quantile(tops, 0.5),
        "top_membership_p10": quantile(tops, 0.1),
        "top_membership_p90": quantile(tops, 0.9),
        "membership_margin_median": quantile(margins, 0.5),
        "membership_margin_p10": quantile(margins, 0.1),
    }


def cluster_sizes(labels: Sequence[int], cluster_count: int) -> list[int]:
    counts = Counter(labels)
    return [counts[index] for index in range(cluster_count)]


def top_values(values: Sequence[object], limit: int = 5) -> list[dict[str, Any]]:
    return [
        {"value": str(value), "count": count} for value, count in Counter(values).most_common(limit)
    ]


def quantile(values: Sequence[float], probability: float) -> float:
    if not values:
        raise ValueError("cannot calculate a quantile of an empty sequence")
    position = (len(values) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return float(values[lower])
    fraction = position - lower
    return float(values[lower] * (1 - fraction) + values[upper] * fraction)


def transform(value: float, name: str) -> float:
    if name == "identity":
        return value
    if name == "log1p":
        if value < 0:
            raise ValueError("log1p features must be non-negative")
        return math.log1p(value)
    raise ValueError(f"unsupported transform: {name}")


def inverse_transform(value: float, name: str) -> float:
    if name == "identity":
        return value
    if name == "log1p":
        return math.expm1(value)
    raise ValueError(f"unsupported transform: {name}")


def read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError(f"expected JSON object in {path}")
    return value


def read_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            value = json.loads(line)
            if not isinstance(value, dict):
                raise ValueError(f"expected JSON objects in {path}")
            rows.append(value)
    return rows


def write_csv(path: Path, rows: Sequence[Mapping[str, Any]]) -> None:
    fieldnames: list[str] = []
    for row in rows:
        for key in row:
            if key not in fieldnames:
                fieldnames.append(key)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def write_json(path: Path, value: Any) -> None:
    path.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
