"""Jedan arhivski collector bundle po procesu. Rezultat ide na stdout kao JSON."""
import argparse
import hashlib
import json
import platform
import resource
import time
from pathlib import Path

from citracer.analysis.accounting import build_execution_account
from citracer.trace.document import build_trace_document, validate_trace_document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    started = time.perf_counter_ns()
    with args.bundle.open(encoding="utf-8") as handle:
        bundle = json.load(handle)
    trace = build_trace_document(bundle, source_bundle_ref=args.bundle.name)
    validate_trace_document(trace)
    account = build_execution_account(trace)
    elapsed_ms = (time.perf_counter_ns() - started) / 1_000_000
    peak_rss_kib = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    # Potpis izlaza nastaje izvan vremenskog i memorijskog uzorka.
    payload = json.dumps(account, sort_keys=True, separators=(",", ":"), allow_nan=False)
    print(json.dumps(dict(elapsed_ms=elapsed_ms, peak_rss_kib=peak_rss_kib,
                          account_sha256=hashlib.sha256(payload.encode()).hexdigest(),
                          trace_schema=trace["schema_version"], account_schema=account["schema"],
                          python=platform.python_version())))


if __name__ == "__main__":
    main()
