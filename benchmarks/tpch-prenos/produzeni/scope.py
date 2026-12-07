"""Run the original SQL loader and evidence readers against a separate campaign directory."""

from pathlib import Path
import importlib
import sys

HERE = Path(__file__).resolve().parent
BASE = HERE.parent
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(HERE))
shared = importlib.import_module("common")

# In this interpreter all imported SF=1 stages share the new journal and owner.
# SOURCE, schema names, DDL, SQL text and dataset contents are identical to the first panel.
ORIGINAL = shared.D
shared.D = shared.ROOT / "local/tpch-sf1-dugi"
shared.OWNER = "citracer-tpch-SF1-600s-net-20261129"
shared.STAGE = "/var/tmp/ct_tpch_sf1_dugi_data"
D = shared.D
