"""Execute the actual C status writer with instrumented allocations and I/O failures."""

from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest

ROOT = Path(__file__).resolve().parents[1]


def run_harness(source):
    header = (ROOT / "extensions/citracer_pg/include/citracer_pg.h").read_text()
    stats = (
        "typedef struct CitracerQueueStats"
        + header.split("typedef struct CitracerQueueStats", 1)[1].split("} CitracerQueueStats;", 1)[
            0
        ]
        + "} CitracerQueueStats;"
    )
    function = (
        "static void\nwrite_status_file(void)"
        + source.split("static void\nwrite_status_file(void)", 1)[1].split(
            "\nstatic void\ncitracer_sigterm", 1
        )[0]
    )
    program = (
        (ROOT / "tests/native/status_writer_harness.c")
        .read_text()
        .replace("@QUEUE_STATS@", stats)
        .replace("@WRITE_STATUS@", function)
    )
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "writer.c"
        path.write_text(program)
        binary = Path(tmp) / "writer"
        subprocess.run(
            ["cc", "-std=c11", "-O1", "-Wall", "-Wextra", str(path), "-o", str(binary)],
            check=True,
            capture_output=True,
        )
        return subprocess.run([str(binary)], text=True, capture_output=True, timeout=30)


class StatusWriterMemoryTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("cc"), "C compiler unavailable")
    def test_reload_grows_actual_buffer_and_keeps_capacity_on_shrink(self):
        source = (ROOT / "extensions/citracer_pg/src/background_worker.c").read_text()
        marker = "void\ncitracer_background_worker_main(Datum main_arg)"
        function = (
            marker
            + source.split(marker, 1)[1].split(
                "\nstatic void\ncitracer_background_worker_shutdown", 1
            )[0]
        )
        program = (
            (ROOT / "tests/native/writer_reload_harness.c")
            .read_text()
            .replace("/* ACTUAL_WRITER_MAIN */", function)
        )
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "reload.c"
            path.write_text(program)
            binary = Path(tmp) / "reload"
            subprocess.run(
                ["cc", "-std=c11", "-O1", "-Wall", "-Wextra", str(path), "-o", str(binary)],
                check=True,
                capture_output=True,
            )
            result = subprocess.run([str(binary)], capture_output=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("cc"), "C compiler unavailable")
    def test_success_and_all_io_failure_paths_release_status_buffer(self):
        result = run_harness((ROOT / "extensions/citracer_pg/src/background_worker.c").read_text())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("800000 status writes", result.stdout)


if __name__ == "__main__":
    unittest.main()
