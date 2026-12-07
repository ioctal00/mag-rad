import importlib.util
import json
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "state_ownership", Path(__file__).parents[1] / "common-scripts/state_ownership.py"
)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def fixture(tmp_path):
    source, target = tmp_path / "archive", tmp_path / "active"
    for root in (source, target):
        (root / "terraform/envs/eu").mkdir(parents=True)
        (root / "terraform/envs/eu/main.tf").write_text("# fixture\n")
    state = source / "terraform/envs/eu/terraform.tfstate"
    state.write_text(json.dumps({"lineage": "same-resource-owner", "serial": 7, "resources": []}))
    return source, target, state


def test_preserves_state_and_detects_archive_reuse(tmp_path):
    source, target, state = fixture(tmp_path)
    original = state.read_bytes()
    module.adopt(source, target)
    assert (target / state.relative_to(source)).read_bytes() == original
    assert state.read_bytes() == original
    module.check(target)
    state.write_text(json.dumps({"lineage": "same-resource-owner", "serial": 8, "resources": []}))
    with pytest.raises(ValueError, match="Archived state changed"):
        module.check(target)


def test_refuses_overwrite_and_missing_ownership(tmp_path):
    source, target, state = fixture(tmp_path)
    with pytest.raises(ValueError, match="not configured"):
        module.check(target)
    destination = target / state.relative_to(source)
    destination.write_text("existing")
    with pytest.raises(ValueError, match="overwrite"):
        module.adopt(source, target)
    assert destination.read_text() == "existing"


def test_init_fresh_allows_clean_clone_and_refuses_overwrite(tmp_path):
    target = tmp_path / "fresh"
    (target / "terraform/envs/eu").mkdir(parents=True)
    doc = module.init_fresh(target)
    assert doc["mode"] == "fresh"
    module.check(target)
    with pytest.raises(ValueError, match="already configured"):
        module.init_fresh(target)

    dirty = tmp_path / "dirty"
    (dirty / "terraform/envs/eu").mkdir(parents=True)
    (dirty / "terraform/envs/eu/terraform.tfstate").write_text("{}")
    with pytest.raises(ValueError, match="Existing local Terraform state"):
        module.init_fresh(dirty)
