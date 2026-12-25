"""Citracer's per-node EXPLAIN hook must survive reentrant plan serialization.

Citus prints the subplans of a distributed plan by running nested executors.
When Citracer serializes the top-level plan at ExecutorEnd, those nested
executors end inside that serialization and serialize again. The hook is
therefore installed once at load time; a serialization only switches the
active ExplainState. Swapping the global hook per serialization made the
nested call save Citracer's own hook as its predecessor (infinite recursion,
SIGSEGV at CLOSE of a traced FDW cursor).
"""

import os
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
EXTENSION = ROOT / "extensions/citracer_pg"
LIVE_SCRIPT = ROOT / "tests/native/citus_subplan_explain_reentrancy.sql"


def function_body(source, name):
    match = re.search(rf"^\w[^\n]*\n{name}\([^)]*\)\n\{{\n(.*?)^\}}", source, re.M | re.S)
    if match is None:
        raise AssertionError(f"{name} not found")
    return match[1]


class ExplainHookReentrancyTest(unittest.TestCase):
    def test_global_hook_is_assigned_only_at_install_and_uninstall(self):
        event = (EXTENSION / "src/event.c").read_text()
        assignments = re.findall(r"^\s*explain_per_node_hook\s*=", event, re.M)
        self.assertEqual(len(assignments), 2)
        self.assertRegex(
            function_body(event, "citracer_explain_hook_install"),
            r"previous_explain_per_node_hook = explain_per_node_hook;\s*"
            r"explain_per_node_hook = citracer_explain_per_node_hook;",
        )
        self.assertIn(
            "explain_per_node_hook = previous_explain_per_node_hook;",
            function_body(event, "citracer_explain_hook_uninstall"),
        )
        serialization = function_body(event, "citracer_capture_event")
        self.assertNotRegex(serialization, r"explain_per_node_hook\s*=")
        self.assertRegex(
            serialization,
            r"active_citracer_explain_state = explain_state;\s*PG_TRY\(\);\s*\{\s*"
            r"ExplainPrintPlan\(explain_state, query_desc\);\s*\}\s*PG_FINALLY\(\);\s*\{\s*"
            r"active_citracer_explain_state = previous_active_es;",
        )

    def test_hook_is_installed_with_executor_hooks(self):
        hooks = (EXTENSION / "src/hooks.c").read_text()
        self.assertIn("citracer_explain_hook_install();",
                      function_body(hooks, "citracer_install_hooks"))
        self.assertIn("citracer_explain_hook_uninstall();",
                      function_body(hooks, "citracer_uninstall_hooks"))

    def test_capability_identifies_fixed_build(self):
        # The version stays 0.10.0; deploy checks read this capability.
        source = (EXTENSION / "src/citracer_pg.c").read_text()
        self.assertIn('\\"reentrant_plan_serialization\\":true', source)

    @unittest.skipUnless(os.environ.get("CITRACER_CITUS_REGRESSION") == "1",
                         "set CITRACER_CITUS_REGRESSION=1 and PGHOST/PGPORT/PGDATABASE "
                         "for a Citus 14 coordinator with citracer_pg preloaded")
    def test_traced_cursor_with_citus_subplans_closes(self):
        psql = shutil.which("psql")
        self.assertIsNotNone(psql, "psql unavailable")
        result = subprocess.run([psql, "-X", "-f", str(LIVE_SCRIPT)],
                                capture_output=True, text=True, timeout=300)
        self.assertEqual(result.returncode, 0, result.stdout[-2000:] + result.stderr[-2000:])
        self.assertIn("citus subplan explain reentrancy passed", result.stdout)


if __name__ == "__main__":
    unittest.main()
