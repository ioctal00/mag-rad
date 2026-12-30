"""Rebuild directional traffic, uncertainty at SQL boundaries and per-second throughput."""

import bisect
import csv
from collections import defaultdict
import gzip
import io
import json

import numpy as np


def load(path):
    return json.loads(path.read_text())


def read_csv(path):
    with path.open() as f:
        return list(csv.DictReader(f))


def write_csv(path, records):
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=records[0].keys(), lineterminator="\n")
        w.writeheader()
        w.writerows(records)


def role(node):
    if "-worker-" in node:
        return "worker"
    if "-coord-" in node:
        return "coord"
    if "-analytics-" in node:
        return "gac"
    raise ValueError(node)


DIRECTIONS = (
    "worker_worker",
    "worker_coord",
    "coord_worker",
    "coord_gac",
    "gac_coord",
    "other",
)
LAYERS = {
    "worker_worker": ("worker_worker",),
    "worker_coordinator": ("worker_coord", "coord_worker"),
    "coordinator_gac": ("coord_gac", "gac_coord"),
    "other": ("other",),
}


def clock_bounds(clocks, node, gac):
    if node == gac:
        return (0.0, 0.0)
    intervals = []
    for phase in clocks.values():

        def offset(samples):
            lo = max(remote - end for start, remote, end in samples)
            hi = min(remote - start for start, remote, end in samples)
            assert lo <= hi
            return lo, hi

        host_lo, host_hi = offset(phase[node])
        gac_lo, gac_hi = offset(phase[gac])
        intervals.append((host_lo - gac_hi, host_hi - gac_lo))
    return min(v[0] for v in intervals), max(v[1] for v in intervals)


class Samples:
    def __init__(self, path, names, offset):
        with gzip.open(path, "rt") as f:
            rows = [json.loads(line) for line in f]
        self.ticks = np.array([r[0] for r in rows], dtype=np.int64)
        before = np.array([r[1] for r in rows], dtype=np.int64) * 1e-9
        after = np.array([r[2] for r in rows], dtype=np.int64) * 1e-9
        mono = np.array([r[3] for r in rows], dtype=np.int64) * 1e-9
        self.earliest = before - offset[1]
        self.latest = after - offset[0]
        self.mid = (before + after) / 2
        self.bytes = np.array([r[4] for r in rows], dtype=np.int64)
        self.packets = np.array([r[5] for r in rows], dtype=np.int64)
        self.col = {name: i for i, name in enumerate(names)}
        assert self.bytes.shape == self.packets.shape == (len(rows), len(names))
        assert np.all(np.diff(self.ticks) > 0) and np.all(after >= before)
        assert np.all(np.diff(self.bytes, axis=0) >= 0) and np.all(
            np.diff(self.packets, axis=0) >= 0
        )
        dt = np.diff(self.mid)
        assert np.all(dt > 0)
        self.good = (np.diff(self.ticks) == 1) & (dt >= 0.75) & (dt <= 1.25)
        self.qc = dict(
            samples=len(rows),
            missing_ticks=int(np.sum(np.diff(self.ticks) - 1)),
            max_read_ms=round(float(max(after - before)) * 1000, 3),
            max_clock_step_ms=round(
                float(max(abs(np.diff(before) - np.diff(mono)))) * 1000, 3
            ),
            min_relative_offset_s=offset[0],
            max_relative_offset_s=offset[1],
        )

    def window(self, start, end):
        # Counted bytes are monotonic. An outside sample encloses everything that
        # could fall in the interval. Both inside samples must be certainly in it.
        left = bisect.bisect_right(self.latest, start) - 1
        right = bisect.bisect_left(self.earliest, end)
        if left < 0 or right >= len(self.ticks):
            raise ValueError("Uncovered measurement boundary")
        a = bisect.bisect_left(self.earliest, start)
        b = bisect.bisect_right(self.latest, end) - 1

        def diff(v):
            inner = v[b] - v[a] if b > a else np.zeros(v.shape[1], dtype=np.int64)
            outer = v[right] - v[left]
            assert np.all(outer >= inner)
            return inner, outer

        full = self.good & (self.earliest[:-1] >= start) & (self.latest[1:] <= end)
        return (
            *diff(self.bytes),
            *diff(self.packets),
            set(map(int, self.ticks[1:][full])),
        )

    def rates(self, ticks, col):
        i = np.searchsorted(self.ticks, ticks)
        return (
            np.diff(self.bytes[:, col])[i - 1] * 8e-6 / (self.mid[i] - self.mid[i - 1])
        )


def compute(src, dst):
    dst.mkdir(parents=True, exist_ok=True)
    meta = load(src / "brojaci.json")
    clocks = load(src / "satovi.json")
    gac = next(n for n in meta if role(n) == "gac")
    data = {
        n: Samples(
            src / "uzorci" / (n + ".jsonl.gz"),
            v["counters"],
            clock_bounds(clocks, n, gac),
        )
        for n, v in meta.items()
    }
    qc = [dict(node=n, **s.qc) for n, s in data.items()]
    write_csv(dst / "kvalitet-uzoraka.csv", qc)
    edges = []
    for a, sa in data.items():
        for b, sb in data.items():
            if a == b:
                continue
            key = role(a) + "_" + role(b)
            direct = key if key in DIRECTIONS else "other"
            edges.append(
                (
                    a,
                    b,
                    direct,
                    sa.col["tx_" + b.replace("-", "_")],
                    sb.col["rx_" + a.replace("-", "_")],
                )
            )
    assert len(edges) == 90
    masks = {k: [i for i, e in enumerate(edges) if e[2] == k] for k in DIRECTIONS}
    output_layers = []
    output_pairs = []
    with (
        (dst / "sekunde.csv.gz").open("wb") as raw,
        gzip.GzipFile(filename="", mode="wb", fileobj=raw, mtime=0) as gz,
        io.TextIOWrapper(gz, encoding="utf-8", newline="") as text,
    ):
        series = csv.writer(text, lineterminator="\n")
        series.writerow(
            [
                "step",
                "window",
                "end_tick_utc",
                "seconds_after_start",
                *[k + "_mbps" for k in DIRECTIONS],
            ]
        )
        runs = read_csv(src / "izvrsenja.csv")
        for run in runs:
            if not run["start"]:
                continue
            for name, begin, finish in [
                ("sql", "start", "end"),
                ("idle", "idle_start", "idle_end"),
            ]:
                start, end = float(run[begin]), float(run[finish])
                duration = end - start
                assert duration > 0
                w = {n: s.window(start, end) for n, s in data.items()}
                ticks = np.array(
                    sorted(set.intersection(*(item[-1] for item in w.values()))),
                    dtype=np.int64,
                )
                totals = np.empty((len(edges), 8), dtype=np.int64)
                rates = np.zeros((len(ticks), len(edges)))
                base = dict(step=run["step"], window=name, seconds=round(duration, 6))
                for i, (a, b, kind, tx, rx) in enumerate(edges):
                    totals[i] = [
                        w[a][0][tx],
                        w[a][1][tx],
                        w[b][0][rx],
                        w[b][1][rx],
                        w[a][2][tx],
                        w[a][3][tx],
                        w[b][2][rx],
                        w[b][3][rx],
                    ]
                    rates[:, i] = data[a].rates(ticks, tx)
                    output_pairs.append(
                        dict(
                            **base,
                            source=a,
                            destination=b,
                            direction=kind,
                            tx_bytes_min=int(totals[i, 0]),
                            tx_bytes_max=int(totals[i, 1]),
                            rx_bytes_min=int(totals[i, 2]),
                            rx_bytes_max=int(totals[i, 3]),
                            tx_packets_min=int(totals[i, 4]),
                            tx_packets_max=int(totals[i, 5]),
                            rx_packets_min=int(totals[i, 6]),
                            rx_packets_max=int(totals[i, 7]),
                            full_seconds=len(ticks),
                            peak_mbps=round(float(max(rates[:, i])), 6)
                            if len(ticks)
                            else None,
                        )
                    )
                directions = np.stack(
                    [rates[:, masks[k]].sum(axis=1) for k in DIRECTIONS], axis=1
                )
                for tick, row in zip(ticks, directions):
                    series.writerow(
                        [
                            run["step"],
                            name,
                            int(tick),
                            round(tick - start, 6),
                            *[f"{v:.6f}" for v in row],
                        ]
                    )
                for mode, groups in [
                    ("direction", {k: (k,) for k in DIRECTIONS}),
                    ("layer", LAYERS),
                ]:
                    for group, kinds in groups.items():
                        idx = [i for k in kinds for i in masks[k]]
                        lo, hi, rlo, rhi, plo, phi, _, _ = map(
                            int, totals[idx, :].sum(axis=0)
                        )
                        per_second = rates[:, idx].sum(axis=1)
                        output_layers.append(
                            dict(
                                **base,
                                mode=mode,
                                group=group,
                                links=len(idx),
                                tx_bytes_min=lo,
                                tx_bytes_max=hi,
                                rx_bytes_min=rlo,
                                rx_bytes_max=rhi,
                                tx_packets_min=plo,
                                tx_packets_max=phi,
                                mean_mbps_min=round(8e-6 * lo / duration, 8),
                                mean_mbps_max=round(8e-6 * hi / duration, 8),
                                full_seconds=len(ticks),
                                peak_mbps=round(float(max(per_second)), 6)
                                if len(ticks)
                                else None,
                            )
                        )
    write_csv(dst / "veze.csv", output_pairs)
    write_csv(dst / "slojevi.csv", output_layers)
    by_step = {r["step"]: r for r in runs}
    by_question = defaultdict(list)
    for entry in output_layers:
        if entry["mode"] == "layer":
            by_question[
                int(by_step[entry["step"]]["q"]), entry["window"], entry["group"]
            ].append(entry)
    summary = []
    for (q, window, layer), records in sorted(by_question.items()):
        n = len(records)
        duration = sum(r["seconds"] for r in records)
        a = sum(r["tx_bytes_min"] for r in records)
        b = sum(r["tx_bytes_max"] for r in records)
        peaks = [r["peak_mbps"] for r in records if r["peak_mbps"] is not None]
        summary.append(
            dict(
                q=q,
                window=window,
                layer=layer,
                attempts=n,
                correct_sql=sum(
                    by_step[r["step"]]["sql_equivalent"] == "True" for r in records
                ),
                complete_traces=sum(
                    by_step[r["step"]]["accepted"] == "True" for r in records
                ),
                timed_out=sum(
                    by_step[r["step"]]["sql_status"] == "timed_out" for r in records
                ),
                seconds=round(duration, 6),
                mean_MB_per_attempt_min=a / n / 1e6,
                mean_MB_per_attempt_max=b / n / 1e6,
                pooled_mean_mbps_min=round(8e-6 * a / duration, 8),
                pooled_mean_mbps_max=round(8e-6 * b / duration, 8),
                peak_full_second_mbps=max(peaks) if peaks else None,
            )
        )
    write_csv(dst / "po-pitanju.csv", summary)
    if (src / "regionalno-spajanje.json").is_file():
        regional_control(src, dst, clocks, meta)


def regional_control(src, dst, clocks, meta):
    control = load(src / "regionalno-spajanje.json")
    reference = control["design"]["coordinator"]
    workers = control["design"]["workers"]
    # These timestamps were taken at the EU coordinator. Align each worker directly to it.
    meters = {
        w: Samples(
            src / "uzorci" / (w + ".jsonl.gz"),
            meta[w]["counters"],
            clock_bounds(clocks, w, reference),
        )
        for w in workers
    }
    result = []
    for r in control["repeats"]:
        a, b = r["start"], r["end"]
        w = {k: meter.window(a, b) for k, meter in meters.items()}
        ticks = np.array(
            sorted(set.intersection(*(x[-1] for x in w.values()))), dtype=np.int64
        )
        bounds = np.zeros(4, dtype=np.int64)
        rates = np.zeros(len(ticks))
        for sender, receiver in (workers, workers[::-1]):
            tx = meters[sender].col["tx_" + receiver.replace("-", "_")]
            rx = meters[receiver].col["rx_" + sender.replace("-", "_")]
            bounds += [
                w[sender][0][tx],
                w[sender][1][tx],
                w[receiver][0][rx],
                w[receiver][1][rx],
            ]
            rates += meters[sender].rates(ticks, tx)
        result.append(
            dict(
                rep=r["rep"],
                seconds=round(b - a, 6),
                tx_bytes_min=int(bounds[0]),
                tx_bytes_max=int(bounds[1]),
                rx_bytes_min=int(bounds[2]),
                rx_bytes_max=int(bounds[3]),
                mean_mbps_min=round(8e-6 * bounds[0] / (b - a), 8),
                mean_mbps_max=round(8e-6 * bounds[1] / (b - a), 8),
                full_seconds=len(ticks),
                peak_mbps=round(float(max(rates)), 6) if len(ticks) else None,
            )
        )
    write_csv(dst / "kontrolno-spajanje.csv", result)
