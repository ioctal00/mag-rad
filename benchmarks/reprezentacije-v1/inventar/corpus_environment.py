"""Deklarisani obim, WAN profil i fetch_size osnovnog korpusa prema protokolima."""
import csv
from decimal import Decimal
from pathlib import Path


def load_corpus_environment():
    path = Path(__file__).with_name("corpus_environment.csv")
    states = {}
    with path.open(newline="") as source:
        for row in csv.DictReader(source):
            state = row["state_id"]
            if state in states:
                raise ValueError(f"Duplikat stanja {state}")
            profiles = []
            for region in ("eu", "us", "apac"):
                values = (row[region+"_"+key] for key in ("delay_ms","jitter_ms","loss_percent","bandwidth_mbit"))
                profiles.append([format(Decimal(v).normalize(), "f") for v in values])
            delays = [p[0] for p in profiles]
            states[state] = dict(data_scale=row["data_scale"], fetch_size=row["fetch_size"],
                                 wan_delay_ms=delays[0] if len(set(delays)) == 1 else "",
                                 wan_delay_profile="|".join(delays),
                                 wan_full_profile="|".join(",".join(p) for p in profiles))
    return states
