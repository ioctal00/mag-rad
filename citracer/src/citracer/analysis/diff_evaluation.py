from __future__ import annotations

import csv
import io
from collections.abc import Mapping, Sequence
from typing import Any

from citracer.comparison.account_diff import build_episode_account_diff
from citracer.comparison.episode import build_execution_episode, execution_by_reference
from citracer.comparison.trace_diff import build_trace_diff_result
from citracer.comparison.trial_diff import build_trial_diff
from citracer.control.runtime import compatible_result_signatures, result_signature
from citracer.core.model import TraceContractError, digest, json_value
from citracer.trace.document import validate_trace_document

DIFF_EVALUATION_SCHEMA = "citracer-diff-evaluation-v1"
DIFF_EVALUATION_MANIFEST_SCHEMA = "citracer-diff-evaluation-manifest-v1"

EXPECTATION_FIELDS = {
    "trace_complete",
    "result_status",
    "morphology",
    "context",
    "reconciliation",
    "required_boundary_kinds",
    "changed_boundary_kinds",
    "stable_boundary_kinds",
    "negative_control",
}


def build_diff_evaluation(
    manifest: Mapping[str, Any],
    loaded_cases: Mapping[
        str, Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]]
    ],
) -> dict[str, Any]:
    """Evaluate a small, declared diff corpus without performance heuristics."""
    validate_manifest(manifest)
    results = []
    for case_spec in manifest["cases"]:
        case_id = str(case_spec["case_id"])
        entries = loaded_cases.get(case_id)
        if not entries:
            raise TraceContractError(f"evaluation case {case_id!r} has no loaded traces")
        results.append(evaluate_case(case_spec, entries))

    status_counts = {
        status: sum(item["status"] == status for item in results)
        for status in ("passed", "review", "failed")
    }
    evaluation = {
        "schema": DIFF_EVALUATION_SCHEMA,
        "contract_status": "evolving",
        "evaluation_id": manifest.get("evaluation_id"),
        "label": manifest.get("label"),
        "summary": {
            "case_count": len(results),
            "status_counts": status_counts,
            "passed": status_counts["passed"] == len(results),
        },
        "cases": results,
        "policy": {
            "performance_thresholds": "not_used",
            "causal_attribution": "not_claimed",
            "runtime_claim": "descriptive_for_observed_cohorts",
            "account_source": "regenerated_from_canonical_traces",
            "fcm": "out_of_scope",
        },
    }
    evaluation["audit_id"] = f"diff-evaluation:{digest(evaluation)}"
    return evaluation


def evaluate_case(
    case_spec: Mapping[str, Any],
    entries: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
) -> dict[str, Any]:
    episode_manifest = {
        key: json_value(case_spec[key])
        for key in (
            "episode_id",
            "label",
            "logical_question_id",
            "states",
            "transitions",
        )
        if case_spec.get(key) is not None
    }
    episode_manifest.setdefault("episode_id", f"evaluation:{case_spec['case_id']}")
    episode = build_execution_episode(entries, episode_manifest)
    comparison = mapping(case_spec.get("comparison"))
    before_state = str(
        comparison.get("from_state") or episode["states"][0]["state_id"]
    )
    after_state = str(
        comparison.get("to_state") or episode["states"][-1]["state_id"]
    )
    trial_diff = build_trial_diff(episode, before_state, after_state)
    before_execution_id = str(
        comparison.get("before_execution_id")
        or mapping(trial_diff["before_state"]["runtime"]).get(
            "representative_execution_id"
        )
        or trial_diff["before_state"]["execution_ids"][0]
    )
    after_execution_id = str(
        comparison.get("after_execution_id")
        or mapping(trial_diff["after_state"]["runtime"]).get(
            "representative_execution_id"
        )
        or trial_diff["after_state"]["execution_ids"][0]
    )
    account_diff = build_episode_account_diff(
        episode, before_execution_id, after_execution_id
    )

    documents = documents_by_execution(episode, entries)
    before_document = documents[before_execution_id]
    after_document = documents[after_execution_id]
    observed_result = compare_results(before_document, after_document)
    transition_manifest = {
        "logical_question_id": episode.get("logical_question_id"),
        "label": case_spec.get("label"),
        "declared_action": comparison.get("declared_action"),
        "result_contract": observed_result["transition_contract"],
    }
    trace_diff = build_trace_diff_result(
        before_document, after_document, transition_manifest
    )

    validations = validate_executions(episode, documents)
    expectations = mapping(case_spec.get("expectations"))
    findings = [
        trace_completeness_finding(expectations, validations),
        result_finding(expectations, observed_result),
        reconciliation_finding(expectations, episode),
        morphology_finding(expectations, account_diff),
        context_finding(expectations, trace_diff),
        *boundary_findings(expectations, episode, account_diff),
    ]
    if bool(expectations.get("negative_control")):
        findings.append(negative_control_finding(account_diff, trace_diff))
    findings = [item for item in findings if item is not None]

    return {
        "case_id": case_spec["case_id"],
        "family": case_spec.get("family"),
        "label": case_spec.get("label"),
        "status": findings_status(findings),
        "comparison": {
            "before_state_id": before_state,
            "after_state_id": after_state,
            "before_execution_id": before_execution_id,
            "after_execution_id": after_execution_id,
            "before_repetition_count": trial_diff["before_state"][
                "execution_count"
            ],
            "after_repetition_count": trial_diff["after_state"][
                "execution_count"
            ],
        },
        "trace_validation": validations,
        "result_contract": observed_result["summary"],
        "account_diff": {
            "account_diff_id": account_diff["account_diff_id"],
            "summary": json_value(account_diff["summary"]),
            "reconciliation": reconciliation_summary(episode),
        },
        "trial_diff": {
            "trial_diff_id": trial_diff["trial_diff_id"],
            "before_runtime": json_value(trial_diff["before_state"]["runtime"]),
            "after_runtime": json_value(trial_diff["after_state"]["runtime"]),
            "runtime_change": json_value(trial_diff["runtime_change"]),
            "account_change_summary": json_value(
                {
                    key: value
                    for key, value in mapping(trial_diff["account_change"]).items()
                    if key != "measurements"
                }
            ),
            "structural_invariants": json_value(
                trial_diff["structural_invariants"]
            ),
        },
        "trace_diff": {
            "diff_id": trace_diff["diff_id"],
            "construction_status": json_value(trace_diff["construction_status"]),
            "comparability": json_value(trace_diff["comparability"]),
            "context_change_count": trace_diff["context_diff"]["change_count"],
            "change_count": trace_diff["change_count"],
        },
        "expectations": json_value(expectations),
        "findings": findings,
    }


def validate_manifest(manifest: Mapping[str, Any]) -> None:
    schema = manifest.get("schema_version")
    if schema != DIFF_EVALUATION_MANIFEST_SCHEMA:
        raise TraceContractError(
            f"evaluation manifest schema_version must be {DIFF_EVALUATION_MANIFEST_SCHEMA!r}"
        )
    cases = manifest.get("cases")
    if not isinstance(cases, list) or not cases:
        raise TraceContractError("evaluation manifest must contain a non-empty cases list")
    seen = set()
    for index, case in enumerate(cases):
        if not isinstance(case, Mapping) or not case.get("case_id"):
            raise TraceContractError(f"evaluation case {index} must contain case_id")
        case_id = str(case["case_id"])
        if case_id in seen:
            raise TraceContractError(f"duplicate evaluation case_id: {case_id}")
        seen.add(case_id)
        states = case.get("states")
        if not isinstance(states, list) or len(states) < 2:
            raise TraceContractError(
                f"evaluation case {case_id!r} requires at least two states"
            )
        expectations = case.get("expectations") or {}
        if not isinstance(expectations, Mapping):
            raise TraceContractError(
                f"evaluation case {case_id!r} expectations must be an object"
            )
        unknown = sorted(set(expectations) - EXPECTATION_FIELDS)
        if unknown:
            raise TraceContractError(
                f"evaluation case {case_id!r} has unknown expectation fields: {unknown}"
            )


def compare_results(
    before: Mapping[str, Any], after: Mapping[str, Any]
) -> dict[str, Any]:
    left = result_signature(dict(before))
    right = result_signature(dict(after))
    if left is None or right is None:
        status = "not_checked"
        comparison_status = "result_signature_unavailable"
    elif not compatible_result_signatures(left, right):
        status = "indeterminate"
        comparison_status = "result_semantics_changed"
    elif left["result_sha256"] == right["result_sha256"]:
        status = "equivalent"
        comparison_status = "compatible_signatures_equal"
    else:
        status = "not_equivalent"
        comparison_status = "compatible_signatures_differ"
    return {
        "summary": {
            "status": status,
            "comparison_status": comparison_status,
            "before_signature_available": left is not None,
            "after_signature_available": right is not None,
            "before": json_value(left),
            "after": json_value(right),
        },
        "transition_contract": {
            "status": status,
            "comparison_status": comparison_status,
            "rule": "captured_result_signature",
            "before_signature": left.get("result_sha256") if left else None,
            "after_signature": right.get("result_sha256") if right else None,
        },
    }


def documents_by_execution(
    episode: Mapping[str, Any],
    entries: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
) -> dict[str, Mapping[str, Any]]:
    documents = {}
    for state in episode.get("states", []):
        for execution in mapping(state).get("executions", []):
            if not isinstance(execution, Mapping):
                continue
            sequence = int(execution["episode_sequence"])
            documents[str(execution["execution_id"])] = entries[sequence][0]
    return documents


def validate_executions(
    episode: Mapping[str, Any], documents: Mapping[str, Mapping[str, Any]]
) -> dict[str, Any]:
    items = []
    for state in episode.get("states", []):
        for execution in mapping(state).get("executions", []):
            if not isinstance(execution, Mapping):
                continue
            execution_id = str(execution["execution_id"])
            validation = validate_trace_document(documents[execution_id])
            items.append(
                {
                    "state_id": execution.get("state_id"),
                    "execution_id": execution_id,
                    "complete": bool(validation.get("complete")),
                    "issue_count": int(validation.get("issue_count") or 0),
                    "incomplete_layers": json_value(
                        validation.get("incomplete_layers") or []
                    ),
                }
            )
    return {
        "execution_count": len(items),
        "complete_count": sum(item["complete"] for item in items),
        "all_complete": all(item["complete"] for item in items),
        "items": items,
    }


def reconciliation_summary(episode: Mapping[str, Any]) -> dict[str, Any]:
    items = []
    for state in episode.get("states", []):
        for execution in mapping(state).get("executions", []):
            if not isinstance(execution, Mapping):
                continue
            dataflow = mapping(
                mapping(mapping(execution.get("account")).get("ledgers")).get(
                    "dataflow"
                )
            )
            reconciliation = mapping(dataflow.get("reconciliation"))
            items.append(
                {
                    "execution_id": execution.get("execution_id"),
                    "status": reconciliation.get("status"),
                    "mismatch_count": int(
                        reconciliation.get("mismatch_count") or 0
                    ),
                }
            )
    return {
        "all_consistent": all(
            item["status"] == "consistent" and item["mismatch_count"] == 0
            for item in items
        ),
        "items": items,
    }


def trace_completeness_finding(
    expectations: Mapping[str, Any], validations: Mapping[str, Any]
) -> dict[str, Any]:
    expected = bool(expectations.get("trace_complete", True))
    observed = bool(validations.get("all_complete"))
    return finding(
        "trace_completeness",
        "passed" if observed == expected else "failed",
        expected=expected,
        observed=observed,
    )


def result_finding(
    expectations: Mapping[str, Any], observed: Mapping[str, Any]
) -> dict[str, Any]:
    expected = str(expectations.get("result_status") or "equivalent")
    actual = str(mapping(observed.get("summary")).get("status"))
    if expected == "any":
        status = "passed"
    elif actual == expected:
        status = "passed"
    elif actual in {"not_checked", "indeterminate"}:
        status = "warning"
    else:
        status = "failed"
    return finding("result_contract", status, expected=expected, observed=actual)


def reconciliation_finding(
    expectations: Mapping[str, Any], episode: Mapping[str, Any]
) -> dict[str, Any]:
    expected = str(expectations.get("reconciliation") or "consistent")
    summary = reconciliation_summary(episode)
    observed = "consistent" if summary["all_consistent"] else "mismatch"
    return finding(
        "typed_boundary_reconciliation",
        "passed" if expected == "any" or observed == expected else "failed",
        expected=expected,
        observed=observed,
    )


def morphology_finding(
    expectations: Mapping[str, Any], account_diff: Mapping[str, Any]
) -> dict[str, Any] | None:
    expected = str(expectations.get("morphology") or "any")
    if expected == "any":
        return None
    observed = "changed" if account_diff["morphology"]["changed"] else "stable"
    return finding(
        "morphology", "passed" if observed == expected else "failed", expected, observed
    )


def context_finding(
    expectations: Mapping[str, Any], trace_diff: Mapping[str, Any]
) -> dict[str, Any] | None:
    expected = str(expectations.get("context") or "any")
    if expected == "any":
        return None
    observed = "changed" if trace_diff["context_diff"]["changed"] else "stable"
    return finding(
        "context", "passed" if observed == expected else "failed", expected, observed
    )


def boundary_findings(
    expectations: Mapping[str, Any],
    episode: Mapping[str, Any],
    account_diff: Mapping[str, Any],
) -> list[dict[str, Any]]:
    before = execution_by_reference(
        episode, account_diff["episode"]["before_execution_id"]
    )
    after = execution_by_reference(
        episode, account_diff["episode"]["after_execution_id"]
    )
    before_kinds = boundary_kinds(mapping(before.get("account")))
    after_kinds = boundary_kinds(mapping(after.get("account")))
    result = []
    for kind in expectations.get("required_boundary_kinds") or []:
        present = str(kind) in before_kinds | after_kinds
        result.append(
            finding(
                f"boundary_present:{kind}",
                "passed" if present else "failed",
                expected="present_in_at_least_one_state",
                observed=present,
            )
        )
    statuses = boundary_change_status(account_diff)
    for kind in expectations.get("changed_boundary_kinds") or []:
        observed = statuses.get(str(kind), "not_observed")
        result.append(
            finding(
                f"boundary_changed:{kind}",
                "passed" if observed == "changed" else "failed",
                expected="changed",
                observed=observed,
            )
        )
    for kind in expectations.get("stable_boundary_kinds") or []:
        observed = statuses.get(str(kind), "not_observed")
        result.append(
            finding(
                f"boundary_stable:{kind}",
                "passed" if observed == "stable" else "failed",
                expected="stable",
                observed=observed,
            )
        )
    return result


def negative_control_finding(
    account_diff: Mapping[str, Any], trace_diff: Mapping[str, Any]
) -> dict[str, Any]:
    morphology_changed = bool(account_diff["morphology"]["changed"])
    boundary_changes = int(
        account_diff["summary"]["changed_boundary_mechanism_count"]
    )
    context_changed = bool(trace_diff["context_diff"]["changed"])
    passed = not morphology_changed and boundary_changes == 0 and not context_changed
    return finding(
        "negative_control",
        "passed" if passed else "failed",
        expected="stable_context_morphology_and_boundary_mechanisms",
        observed={
            "morphology_changed": morphology_changed,
            "changed_boundary_mechanism_count": boundary_changes,
            "context_changed": context_changed,
        },
    )


def boundary_kinds(account: Mapping[str, Any]) -> set[str]:
    ledgers = mapping(account.get("ledgers"))
    dataflow = mapping(ledgers.get("dataflow"))
    boundaries = mapping(dataflow.get("typed_boundaries"))
    return {str(key) for key in mapping(boundaries.get("rollups"))}


def boundary_change_status(account_diff: Mapping[str, Any]) -> dict[str, str]:
    levels = mapping(mapping(account_diff.get("typed_boundaries")).get("levels"))
    mechanism = mapping(levels.get("mechanism_only"))
    result = {}
    for item in mechanism.get("matched_scopes", []):
        if not isinstance(item, Mapping):
            continue
        result[str(item.get("boundary_kind"))] = (
            "changed"
            if int(item.get("change_count") or 0)
            or item.get("only_before")
            or item.get("only_after")
            else "stable"
        )
    for name in ("only_before", "only_after"):
        for item in mechanism.get(name, []):
            if isinstance(item, Mapping):
                result[str(item.get("boundary_kind"))] = "changed"
    return result


def finding(
    finding_id: str,
    status: str,
    expected: Any = None,
    observed: Any = None,
) -> dict[str, Any]:
    return {
        "finding_id": finding_id,
        "status": status,
        "expected": json_value(expected),
        "observed": json_value(observed),
    }


def findings_status(findings: Sequence[Mapping[str, Any]]) -> str:
    statuses = {str(item.get("status")) for item in findings}
    if "failed" in statuses:
        return "failed"
    if "warning" in statuses:
        return "review"
    return "passed"


def render_evaluation_csv(evaluation: Mapping[str, Any]) -> str:
    output = io.StringIO()
    fields = (
        "case_id",
        "family",
        "status",
        "before_repetitions",
        "after_repetitions",
        "result_status",
        "all_traces_complete",
        "morphology_changed",
        "context_change_count",
        "changed_values",
        "not_comparable_values",
        "before_runtime_median_ms",
        "after_runtime_median_ms",
        "failed_findings",
        "warning_findings",
    )
    writer = csv.DictWriter(output, fieldnames=fields)
    writer.writeheader()
    for case in evaluation.get("cases", []):
        if not isinstance(case, Mapping):
            continue
        comparison = mapping(case.get("comparison"))
        account = mapping(mapping(case.get("account_diff")).get("summary"))
        trial = mapping(case.get("trial_diff"))
        before_runtime = mapping(trial.get("before_runtime"))
        after_runtime = mapping(trial.get("after_runtime"))
        trace_diff = mapping(case.get("trace_diff"))
        findings = [
            item for item in case.get("findings", []) if isinstance(item, Mapping)
        ]
        writer.writerow(
            {
                "case_id": case.get("case_id"),
                "family": case.get("family"),
                "status": case.get("status"),
                "before_repetitions": comparison.get("before_repetition_count"),
                "after_repetitions": comparison.get("after_repetition_count"),
                "result_status": mapping(case.get("result_contract")).get("status"),
                "all_traces_complete": mapping(case.get("trace_validation")).get(
                    "all_complete"
                ),
                "morphology_changed": account.get("morphology_changed"),
                "context_change_count": trace_diff.get("context_change_count"),
                "changed_values": account.get("changed_value_count"),
                "not_comparable_values": account.get(
                    "not_comparable_value_count"
                ),
                "before_runtime_median_ms": before_runtime.get("median_ms"),
                "after_runtime_median_ms": after_runtime.get("median_ms"),
                "failed_findings": ";".join(
                    str(item.get("finding_id"))
                    for item in findings
                    if item.get("status") == "failed"
                ),
                "warning_findings": ";".join(
                    str(item.get("finding_id"))
                    for item in findings
                    if item.get("status") == "warning"
                ),
            }
        )
    return output.getvalue()


def render_evaluation_markdown(evaluation: Mapping[str, Any]) -> str:
    summary = mapping(evaluation.get("summary"))
    lines = [
        f"# {evaluation.get('label') or 'Citracer diff evaluation'}",
        "",
        f"Audit ID: `{evaluation.get('audit_id')}`",
        "",
        "This report checks declared trace, accounting, and diff invariants. "
        "It does not rank performance or claim root cause.",
        "",
        "| Case | Family | Status | Runs | Result | Changed values | Review |",
        "| --- | --- | --- | ---: | --- | ---: | --- |",
    ]
    for case in evaluation.get("cases", []):
        if not isinstance(case, Mapping):
            continue
        comparison = mapping(case.get("comparison"))
        account = mapping(mapping(case.get("account_diff")).get("summary"))
        findings = [
            item for item in case.get("findings", []) if isinstance(item, Mapping)
        ]
        review = ", ".join(
            str(item.get("finding_id"))
            for item in findings
            if item.get("status") != "passed"
        ) or "-"
        lines.append(
            "| {case} | {family} | **{status}** | {before} + {after} | "
            "{result} | {changed} | {review} |".format(
                case=case.get("case_id"),
                family=case.get("family") or "-",
                status=case.get("status"),
                before=comparison.get("before_repetition_count"),
                after=comparison.get("after_repetition_count"),
                result=mapping(case.get("result_contract")).get("status"),
                changed=account.get("changed_value_count"),
                review=review,
            )
        )
    lines.extend(
        [
            "",
            "## Summary",
            "",
            f"- Cases: {summary.get('case_count')}",
            f"- Passed: {mapping(summary.get('status_counts')).get('passed', 0)}",
            f"- Review: {mapping(summary.get('status_counts')).get('review', 0)}",
            f"- Failed: {mapping(summary.get('status_counts')).get('failed', 0)}",
            "",
        ]
    )
    return "\n".join(lines)


def mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}
