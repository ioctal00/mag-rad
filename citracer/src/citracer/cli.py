from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from citracer.analysis.accounting import build_execution_account
from citracer.analysis.diff_evaluation import (
    build_diff_evaluation,
    render_evaluation_csv,
    render_evaluation_markdown,
)
from citracer.analysis.fcm import attach_fcm_projection
from citracer.analysis.metric_catalog import metric_catalog_document
from citracer.comparison.account_diff import (
    build_episode_account_diff,
    build_trace_account_diff,
)
from citracer.comparison.episode import build_execution_episode
from citracer.comparison.memory import build_episode_memory, retrieve_experiences
from citracer.comparison.trial_diff import build_trial_diff
from citracer.comparison.trace_diff import build_trace_diff_result
from citracer.core.evidence import OutputPolicy
from citracer.core.model import TraceContractError, json_value
from citracer.core.sql import sql_hash
from citracer.output.text import render_text
from citracer.trace.document import (
    build_trace_document,
    is_trace_document,
    prepare_trace_document,
    validate_trace_document,
)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(
        prog="citracer",
        description="Reconstruct PostgreSQL/FDW/Citus execution traces.",
    )
    commands = root.add_subparsers(dest="command", required=True)

    metrics = commands.add_parser(
        "metrics", help="Print the derived metric and plan-property catalog"
    )
    metrics.add_argument("-o", "--output", type=Path)

    build = commands.add_parser(
        "build", help="Build a trace document from a collector bundle"
    )
    build.add_argument("input", type=Path)
    build.add_argument("-o", "--output", type=Path)
    add_context_arguments(build)

    validate = commands.add_parser(
        "validate", help="Validate a bundle or trace document"
    )
    validate.add_argument("input", type=Path)
    add_context_arguments(validate)

    show = commands.add_parser(
        "show", help="Render a bundle or trace document"
    )
    show.add_argument("input", type=Path)
    show.add_argument("--format", choices=("text", "json"), default="text")
    show.add_argument("--task-mode", choices=("summary", "all"), default="summary")
    add_context_arguments(show)

    compare = commands.add_parser(
        "compare",
        help="Build a typed before/after trace diff",
    )
    compare.add_argument(
        "before", type=Path, help="Before trace document or collector bundle"
    )

    account = commands.add_parser(
        "account",
        help="Extract a compact multi-ledger execution account from one trace",
    )
    account.add_argument("input", type=Path)
    account.add_argument("-o", "--output", type=Path)

    account_diff = commands.add_parser(
        "account-diff",
        help="Compare dimensionally compatible account values from two traces",
    )
    account_diff.add_argument("before", type=Path)
    account_diff.add_argument("after", type=Path)
    account_diff.add_argument("-o", "--output", type=Path)

    episode = commands.add_parser(
        "episode",
        help="Build an episode of ordered states and repeated trace captures",
    )
    episode.add_argument("manifest", type=Path)
    episode.add_argument("-o", "--output", type=Path)

    episode_diff = commands.add_parser(
        "episode-diff",
        help="Compare any two execution accounts embedded in an episode",
    )
    episode_diff.add_argument("episode", type=Path)
    episode_diff.add_argument("--from", dest="before_ref", required=True)
    episode_diff.add_argument("--to", dest="after_ref", required=True)
    episode_diff.add_argument("-o", "--output", type=Path)

    trial_diff = commands.add_parser(
        "trial-diff",
        help="Compare descriptive runtime cohorts for two episode states",
    )
    trial_diff.add_argument("episode", type=Path)
    trial_diff.add_argument("--from-state", dest="before_state_ref", required=True)
    trial_diff.add_argument("--to-state", dest="after_state_ref", required=True)
    trial_diff.add_argument("-o", "--output", type=Path)

    evaluate_diff = commands.add_parser(
        "evaluate-diff-corpus",
        help="Run a manifest-driven accounting and diff validation pack",
    )
    evaluate_diff.add_argument("manifest", type=Path)
    evaluate_diff.add_argument("--output-dir", type=Path, required=True)
    compare.add_argument(
        "after", type=Path, help="After trace document or collector bundle"
    )
    compare.add_argument(
        "--transition",
        type=Path,
        help="Optional JSON manifest declaring trace groups, an opaque action, and result contract",
    )
    compare.add_argument("-o", "--output", type=Path)
    compare.add_argument(
        "--detail-level",
        choices=("compact", "full"),
        default="compact",
        help="compact summarizes repeated diff items; full lists every item",
    )
    compare.add_argument(
        "--detail-item-limit",
        type=int,
        help=(
            "Maximum items per repeated diff collection in compact output "
            "(default: 50)"
        ),
    )

    memory_build = commands.add_parser(
        "memory-build",
        help="Build an episode memory from reusable trace diff results",
    )
    memory_build.add_argument(
        "manifest",
        type=Path,
        help="JSON manifest listing diff, before trace, and after trace paths",
    )
    memory_build.add_argument("-o", "--output", type=Path, required=True)

    memory_retrieve = commands.add_parser(
        "memory-retrieve",
        help="Retrieve relevant measured episodes without recommending an action",
    )
    memory_retrieve.add_argument("current", type=Path)
    memory_retrieve.add_argument("memory", type=Path)
    memory_retrieve.add_argument("-o", "--output", type=Path)
    memory_retrieve.add_argument("--query-identity", type=Path)
    memory_retrieve.add_argument("--feature-contract", type=Path)
    memory_retrieve.add_argument("--as-of")
    memory_retrieve.add_argument("--top-k", type=int, default=5)
    memory_retrieve.add_argument(
        "--allow-unknown-context",
        action="store_true",
        help="Include episodes whose required context fields were not recorded",
    )
    memory_retrieve.add_argument(
        "--minimum-structural-similarity", type=float, default=0.25
    )
    memory_retrieve.add_argument(
        "--allow-partial-evidence",
        action="store_true",
        help="Audit retrieval even when the current or stored trace is incomplete",
    )

    identify_sql = commands.add_parser(
        "identify-sql",
        help="Create a query-identity object from one SQL file",
    )
    identify_sql.add_argument("sql", type=Path)
    identify_sql.add_argument("--logical-question-id")
    identify_sql.add_argument("--query-variant-id")
    identify_sql.add_argument("-o", "--output", type=Path)

    fcm_project = commands.add_parser(
        "fcm-project",
        help="Attach memberships from an already frozen descriptive FCM model",
    )
    fcm_project.add_argument("input", type=Path)
    fcm_project.add_argument("model", type=Path)
    fcm_project.add_argument("-o", "--output", type=Path)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        if args.command == "metrics":
            write_json(metric_catalog_document(), args.output)
            return 0
        if args.command == "fcm-project":
            document = load_document(args.input)
            write_json(attach_fcm_projection(document, read_json(args.model)), args.output)
            return 0
        if args.command == "identify-sql":
            sql = args.sql.read_text(encoding="utf-8")
            identity = {
                "normalized_sql_hash": sql_hash(sql),
            }
            if args.logical_question_id:
                identity["logical_question_id"] = args.logical_question_id
            if args.query_variant_id:
                identity["query_variant_id"] = args.query_variant_id
            write_json(identity, args.output)
            return 0
        if args.command == "account":
            write_json(
                build_execution_account(
                    load_document(args.input), trace_ref=str(args.input)
                ),
                args.output,
            )
            return 0
        if args.command == "account-diff":
            write_json(
                build_trace_account_diff(
                    load_document(args.before), load_document(args.after)
                ),
                args.output,
            )
            return 0
        if args.command == "episode":
            manifest = read_json(args.manifest)
            entries = load_execution_episode_entries(manifest, args.manifest.parent)
            write_json(build_execution_episode(entries, manifest), args.output)
            return 0
        if args.command == "episode-diff":
            episode = read_json(args.episode)
            write_json(
                build_episode_account_diff(
                    episode, args.before_ref, args.after_ref
                ),
                args.output,
            )
            return 0
        if args.command == "trial-diff":
            episode = read_json(args.episode)
            write_json(
                build_trial_diff(
                    episode, args.before_state_ref, args.after_state_ref
                ),
                args.output,
            )
            return 0
        if args.command == "evaluate-diff-corpus":
            manifest = read_json(args.manifest)
            loaded_cases = load_diff_evaluation_cases(
                manifest, args.manifest.parent
            )
            evaluation = build_diff_evaluation(manifest, loaded_cases)
            args.output_dir.mkdir(parents=True, exist_ok=True)
            write_json(evaluation, args.output_dir / "audit.json")
            (args.output_dir / "summary.csv").write_text(
                render_evaluation_csv(evaluation), encoding="utf-8"
            )
            (args.output_dir / "summary.md").write_text(
                render_evaluation_markdown(evaluation), encoding="utf-8"
            )
            return 0 if evaluation["summary"]["passed"] else 2
        if args.command == "memory-build":
            manifest = read_json(args.manifest)
            episodes = load_episode_manifest(manifest, args.manifest.parent)
            write_json(build_episode_memory(episodes), args.output)
            return 0
        if args.command == "memory-retrieve":
            current = load_document(args.current)
            memory = read_json(args.memory)
            identity = read_json(args.query_identity) if args.query_identity else None
            feature_contract = (
                read_json(args.feature_contract) if args.feature_contract else None
            )
            result = retrieve_experiences(
                current,
                memory,
                query_identity=identity,
                as_of=args.as_of,
                feature_contract=feature_contract,
                top_k=args.top_k,
                minimum_structural_similarity=args.minimum_structural_similarity,
                allow_unknown_context=args.allow_unknown_context,
                allow_partial_evidence=args.allow_partial_evidence,
            )
            write_json(result, args.output)
            return 0
        if args.command == "compare":
            before = load_document(args.before)
            after = load_document(args.after)
            manifest = read_json(args.transition) if args.transition else None
            write_json(
                build_trace_diff_result(
                    before,
                    after,
                    manifest,
                    output_policy=output_policy(
                        args.detail_level, None, args.detail_item_limit
                    ),
                ),
                args.output,
            )
            return 0
        raw = read_json(args.input)
        if is_trace_document(raw):
            if (
                args.topology is not None
                or args.physical_observations is not None
                or args.execution_context is not None
                or args.detail_level is not None
                or args.evidence_ref_limit is not None
                or args.detail_item_limit is not None
            ):
                raise TraceContractError(
                    "context and output-policy options apply only to raw Collector bundles"
                )
            document = prepare_trace_document(raw)
        else:
            document = build_trace_document(
                add_context(
                    raw,
                    args.topology,
                    args.physical_observations,
                    args.execution_context,
                ),
                output_policy=output_policy(
                    args.detail_level,
                    args.evidence_ref_limit,
                    args.detail_item_limit,
                ),
                source_bundle_ref=str(args.input),
            )
        if args.command == "build":
            write_json(document, args.output)
            return 0
        if args.command == "validate":
            result = validate_trace_document(document)
            print(json.dumps(result, indent=2, ensure_ascii=False))
            return 0 if result["complete"] else 2
        if args.format == "json":
            print(json.dumps(document, indent=2, ensure_ascii=False))
        else:
            print(render_text(document, task_mode=args.task_mode), end="")
        return 0
    except (OSError, json.JSONDecodeError, TraceContractError, KeyError) as exc:
        print(f"citracer: {exc}", file=sys.stderr)
        return 1


def load_document(path: Path) -> Mapping[str, Any]:
    raw = read_json(path)
    return (
        prepare_trace_document(raw)
        if is_trace_document(raw)
        else build_trace_document(raw, source_bundle_ref=str(path))
    )


def read_json(path: Path) -> Mapping[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, Mapping):
        raise TraceContractError("input JSON must be an object")
    return value


def add_context_arguments(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--detail-level",
        choices=("compact", "full"),
        help=(
            "compact retains checksums and bounded references; full also embeds "
            "raw artifact payloads and all evidence references"
        ),
    )
    command.add_argument(
        "--evidence-ref-limit",
        type=int,
        help="Maximum direct node references per metric in compact output (default: 8)",
    )
    command.add_argument(
        "--detail-item-limit",
        type=int,
        help="Maximum items in compact repeated-detail collections (default: 50)",
    )
    command.add_argument(
        "--topology",
        type=Path,
        help="Optional physical topology metadata JSON",
    )
    command.add_argument(
        "--physical-observations",
        type=Path,
        help="Optional list of host-window observations retained as context",
    )
    command.add_argument(
        "--execution-context",
        type=Path,
        help=(
            "Optional object with dataset, configuration, versions, topology, "
            "instrumentation, outcomes, or result_evidence"
        ),
    )


def add_context(
    raw: Mapping[str, Any],
    topology_path: Path | None,
    observations_path: Path | None,
    execution_context_path: Path | None,
) -> Mapping[str, Any]:
    if (
        topology_path is None
        and observations_path is None
        and execution_context_path is None
    ):
        return raw
    result = dict(raw)
    if execution_context_path is not None:
        context = json.loads(execution_context_path.read_text(encoding="utf-8"))
        if not isinstance(context, Mapping):
            raise TraceContractError("execution context JSON must be an object")
        result["execution_context"] = dict(context)
    if topology_path is not None:
        topology = json.loads(topology_path.read_text(encoding="utf-8"))
        if not isinstance(topology, Mapping):
            raise TraceContractError("topology JSON must be an object")
        result["topology"] = topology
        context = dict(result.get("execution_context") or {})
        context["topology"] = dict(topology)
        result["execution_context"] = context
    if observations_path is not None:
        observations = json.loads(observations_path.read_text(encoding="utf-8"))
        if not isinstance(observations, list):
            raise TraceContractError("physical observations JSON must be a list")
        result["physical_observations"] = observations
    return result


def output_policy(
    detail_level: str | None,
    evidence_ref_limit: int | None,
    detail_item_limit: int | None,
) -> OutputPolicy:
    level = detail_level or "compact"
    if evidence_ref_limit is not None and evidence_ref_limit < 0:
        raise TraceContractError("evidence reference limit cannot be negative")
    if detail_item_limit is not None and detail_item_limit < 0:
        raise TraceContractError("detail item limit cannot be negative")
    if level == "full" and (
        evidence_ref_limit is not None or detail_item_limit is not None
    ):
        raise TraceContractError(
            "full detail retains all references and items; omit compact limits"
        )
    default = OutputPolicy.for_detail_level(level)
    return OutputPolicy(
        detail_level=level,
        evidence_ref_limit=(
            default.evidence_ref_limit
            if evidence_ref_limit is None
            else evidence_ref_limit
        ),
        detail_item_limit=(
            default.detail_item_limit
            if detail_item_limit is None
            else detail_item_limit
        ),
    )


def write_json(value: Mapping[str, Any], path: Path | None) -> None:
    content = json.dumps(value, indent=2, ensure_ascii=False) + "\n"
    if path is None:
        print(content, end="")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def load_episode_manifest(
    manifest: Mapping[str, Any], base: Path
) -> list[tuple[Mapping[str, Any], Mapping[str, Any], Mapping[str, Any], Mapping[str, Any]]]:
    entries = manifest.get("episodes")
    if not isinstance(entries, list) or not entries:
        raise TraceContractError("memory manifest must contain a non-empty episodes list")
    result = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping):
            raise TraceContractError(f"memory manifest episode {index} must be an object")
        paths = {}
        for name in ("diff", "before", "after"):
            value = entry.get(name)
            if not value:
                raise TraceContractError(f"memory manifest episode {index} lacks {name}")
            path = Path(str(value))
            paths[name] = path if path.is_absolute() else base / path
        result.append(
            (
                read_json(paths["diff"]),
                load_document(paths["before"]),
                load_document(paths["after"]),
                {
                    **dict(entry.get("source") or {}),
                    "diff_ref": str(entry["diff"]),
                    "before_trace_ref": str(entry["before"]),
                    "after_trace_ref": str(entry["after"]),
                },
            )
        )
    return result


def load_execution_episode_entries(
    manifest: Mapping[str, Any], base: Path
) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    states = manifest.get("states")
    if not isinstance(states, list) or not states:
        raise TraceContractError(
            "episode manifest must contain a non-empty states list"
        )
    result = []
    for state_index, state in enumerate(states):
        if not isinstance(state, Mapping) or not state.get("state_id"):
            raise TraceContractError(
                f"episode manifest state {state_index} must contain state_id"
            )
        executions = state.get("executions")
        if not isinstance(executions, list) or not executions:
            raise TraceContractError(
                f"episode manifest state {state_index} must contain executions"
            )
        for execution_index, value in enumerate(executions):
            if not isinstance(value, Mapping) or not value.get("trace"):
                raise TraceContractError(
                    "episode manifest execution "
                    f"{state_index}.{execution_index} must contain a trace path"
                )
            trace_path = Path(str(value["trace"]))
            if not trace_path.is_absolute():
                trace_path = base / trace_path
            metadata = {
                key: json_value(item) for key, item in value.items() if key != "trace"
            }
            metadata["state_id"] = str(state["state_id"])
            metadata["trace_ref"] = str(value["trace"])
            result.append((load_document(trace_path), metadata))
    return result


def load_diff_evaluation_cases(
    manifest: Mapping[str, Any], base: Path
) -> dict[str, list[tuple[Mapping[str, Any], Mapping[str, Any]]]]:
    cases = manifest.get("cases")
    if not isinstance(cases, list) or not cases:
        raise TraceContractError(
            "evaluation manifest must contain a non-empty cases list"
        )
    result = {}
    for index, case in enumerate(cases):
        if not isinstance(case, Mapping) or not case.get("case_id"):
            raise TraceContractError(f"evaluation case {index} must contain case_id")
        result[str(case["case_id"])] = load_execution_episode_entries(case, base)
    return result
