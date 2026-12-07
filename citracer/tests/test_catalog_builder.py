from __future__ import annotations

import json
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from citracer.control.catalog_builder import (
    build_latest_trace_catalog,
    build_trace_catalog,
    relocate_trace_catalog,
    write_trace_catalog,
)
from citracer.control.config import load_controller_config
from citracer.control.examples import TraceExampleCatalog


class TraceCatalogBuilderTests(unittest.TestCase):
    def test_builds_catalog_from_complete_campaign_without_copying_traces(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            panel_path = self._write_panel(root)
            index_path = self._write_campaign(root, "complete")
            base_catalog = root / "base-catalog.json"
            template_sql = root / "template.sql"
            template_sql.write_text("SELECT count(*) FROM public.events;\n", encoding="utf-8")
            base_catalog.write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-trace-catalog-v1",
                        "query_templates": [
                            {
                                "template_id": "quick-count",
                                "sql_path": "template.sql",
                                "recommended": True,
                            }
                        ],
                        "examples": [],
                    }
                ),
                encoding="utf-8",
            )

            catalog = build_trace_catalog(
                index_path,
                panel_path,
                base_catalog_path=base_catalog,
            )
            output_path = root / "generated-catalog.json"
            write_trace_catalog(catalog, output_path)
            loaded = TraceExampleCatalog(output_path)

            self.assertEqual(len(loaded), 2)
            self.assertEqual(len(loaded.list_templates()), 1)
            self.assertEqual(
                loaded.get("01-before").trace_path,
                index_path.parent / "runs" / "01-before" / "trace" / "trace-document.json",
            )
            self.assertEqual(loaded.list()[0]["sql"], "SELECT 1;\n")
            self.assertEqual(loaded.list()[0]["pair_role"], "before")
            self.assertEqual(loaded.list()[1]["pair_role"], "after")

    def test_composes_latest_valid_trace_per_execution(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            panel_path = self._write_panel(root)
            baseline = self._write_campaign(
                root, "complete", execution_ids=("01-before", "02-after")
            )
            rerun = self._write_campaign(
                root, "newer-targeted", execution_ids=("02-after",)
            )
            rerun.touch()

            catalog = build_latest_trace_catalog(root / "campaigns", panel_path)

            examples = {item["example_id"]: item for item in catalog["examples"]}
            self.assertIn(
                str(baseline.parent / "runs" / "01-before"),
                examples["01-before"]["trace_path"],
            )
            self.assertIn(
                str(rerun.parent / "runs" / "02-after"),
                examples["02-after"]["trace_path"],
            )
            self.assertEqual(
                catalog["source"]["kind"], "composite_campaign_trace_indexes"
            )
            self.assertEqual(len(catalog["source"]["trace_indexes"]), 2)

    def test_controller_catalog_path_can_be_overridden_for_local_dev(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            override = root / "generated-catalog.json"
            override.write_text("{}\n", encoding="utf-8")
            nodes = root / "nodes.json"
            nodes.write_text("{}\n", encoding="utf-8")
            config_path = root / "controller.json"
            config_path.write_text(
                json.dumps(
                    {
                        "server_id": "test",
                        "data_dir": "runs",
                        "nodes_file": "nodes.json",
                        "trace_catalog_file": "old-catalog.json",
                        "targets": [
                            {
                                "target_id": "gac",
                                "node_id": "gac-1",
                                "database": "analytics",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )

            with patch.dict(
                "os.environ", {"CITRACER_TRACE_CATALOG_FILE": str(override)}, clear=False
            ):
                configured = load_controller_config(config_path)

            self.assertEqual(configured.trace_catalog_file, override.resolve())

    def test_relocates_catalog_to_existing_controller_run_store(self) -> None:
        with TemporaryDirectory() as temporary:
            root = Path(temporary)
            panel_path = self._write_panel(root)
            index_path = self._write_campaign(root, "complete")
            source_root = root / "source"
            template_path = source_root / "examples" / "queries" / "count.sql"
            template_path.parent.mkdir(parents=True)
            template_path.write_text("SELECT count(*) FROM t;\n", encoding="utf-8")
            base_catalog = source_root / "examples" / "catalog.json"
            base_catalog.write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-trace-catalog-v1",
                        "query_templates": [
                            {"template_id": "count", "sql_path": "queries/count.sql"}
                        ],
                        "examples": [],
                    }
                ),
                encoding="utf-8",
            )

            catalog = build_trace_catalog(
                index_path, panel_path, base_catalog_path=base_catalog
            )
            relocated = relocate_trace_catalog(
                catalog,
                local_source_root=source_root,
                installed_source_root=Path("/opt/citracer-controller"),
                run_store_root=Path("/var/lib/citracer-controller/runs"),
            )

            self.assertEqual(
                relocated["query_templates"][0]["sql_path"],
                "/opt/citracer-controller/examples/queries/count.sql",
            )
            self.assertEqual(
                relocated["examples"][0]["trace_path"],
                "/var/lib/citracer-controller/runs/01-before/trace/trace-document.json",
            )
            self.assertEqual(
                relocated["examples"][0]["sql_path"],
                "/var/lib/citracer-controller/runs/01-before/query.sql",
            )

    def _write_panel(self, root: Path) -> Path:
        panel_path = root / "panel.json"
        panel_path.write_text(
            json.dumps(
                {
                    "schema_version": "citracer-mechanism-diff-panel-v1",
                    "panel_id": "test-panel",
                    "executions": [
                        {
                            "execution_id": execution_id,
                            "phase": "test-phase",
                            "label": label,
                            "logical_question_id": "test-question",
                            "query_variant_id": role,
                        }
                        for execution_id, role, label in (
                            ("01-before", "before", "before state"),
                            ("02-after", "after", "after state"),
                        )
                    ],
                    "comparisons": [
                        {
                            "comparison_id": "fdw-change",
                            "before_execution_id": "01-before",
                            "after_execution_id": "02-after",
                        }
                    ],
                }
            ),
            encoding="utf-8",
        )
        return panel_path

    def _write_campaign(
        self,
        root: Path,
        name: str,
        *,
        execution_ids: tuple[str, ...] = ("01-before", "02-after"),
    ) -> Path:
        campaign = root / "campaigns" / name
        captures = campaign / "captures"
        traces = []
        for execution_id in execution_ids:
            run = captures / "runs" / execution_id
            trace_path = run / "trace" / "trace-document.json"
            trace_path.parent.mkdir(parents=True, exist_ok=True)
            trace_path.write_text(
                json.dumps(
                    {
                        "schema_version": "citracer-trace-document-v5",
                        "document_id": execution_id,
                        "trace_token": execution_id,
                    }
                ),
                encoding="utf-8",
            )
            (run / "query.sql").write_text("SELECT 1;\n", encoding="utf-8")
            traces.append(
                {
                    "execution_id": execution_id,
                    "status": "complete",
                    "trace_validation": {
                        "status": "passed",
                        "path": str(trace_path),
                    },
                    "expectation_validation": {"status": "passed"},
                }
            )
        index_path = captures / "modern-trace-index.json"
        index_path.write_text(
            json.dumps(
                {
                    "schema_version": "citracer-modern-trace-index-v1",
                    "trace_document_schema_version": "citracer-trace-document-v5",
                    "traces": traces,
                }
            ),
            encoding="utf-8",
        )
        completed = len(execution_ids)
        (campaign / "suite-summary.json").write_text(
            json.dumps(
                {
                    "failure_count": 0,
                    "planned_execution_count": len(execution_ids),
                    "panel_summary": {
                        "requested_runs": len(execution_ids),
                        "complete_runs": completed,
                        "valid_trace_documents": completed,
                    },
                }
            ),
            encoding="utf-8",
        )
        return index_path


if __name__ == "__main__":
    unittest.main()
