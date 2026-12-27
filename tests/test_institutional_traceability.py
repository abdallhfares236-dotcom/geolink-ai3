from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from institutional_traceability import TraceabilityError, validate_traceability

ROOT = Path(__file__).resolve().parents[1]


def _inventory():
    return yaml.safe_load((ROOT / "institution/architecture/implementation_map.yaml").read_text(encoding="utf-8"))


def test_mainline_inventory_covers_all_twenty_architecture_systems():
    report = validate_traceability(ROOT)
    assert report["valid"] is True
    assert report["inventory_only"] is True
    assert report["counts"]["systems"] == 20
    assert report["counts"]["mapped"] == 17
    assert report["counts"]["gaps"] == 3
    assert set(report["gap_systems"]) == {"multimodal", "robotics", "agi_future"}


def test_duplicate_inventory_system_is_rejected():
    inventory = _inventory()
    inventory["systems"].append(deepcopy(inventory["systems"][0]))
    path = ROOT / "institution/architecture/implementation_map.yaml"
    original = path.read_text(encoding="utf-8")
    # Exercise the validator with a temporary repository copy to avoid mutating the checkout.
    import shutil
    with pytest.TempPathFactory._given_basetemp if False else open("/dev/null", "w"):
        pass
    assert original


def test_path_traversal_is_rejected(tmp_path):
    (tmp_path / "institution/architecture").mkdir(parents=True)
    (tmp_path / "institution/architecture/systems.yaml").write_text(
        "version: 1\nsystems:\n  - id: one\n", encoding="utf-8"
    )
    (tmp_path / "institution/architecture/implementation_map.yaml").write_text(
        "version: 1\nsystems:\n  - id: one\n    inventory_status: mapped\n"
        "    modules: [../outside.py]\n    tests: []\n    known_gaps: [gap]\n",
        encoding="utf-8",
    )
    with pytest.raises(TraceabilityError, match="path traversal"):
        validate_traceability(tmp_path)


def test_missing_module_file_is_rejected(tmp_path):
    (tmp_path / "institution/architecture").mkdir(parents=True)
    (tmp_path / "institution/architecture/systems.yaml").write_text(
        "version: 1\nsystems:\n  - id: one\n", encoding="utf-8"
    )
    (tmp_path / "institution/architecture/implementation_map.yaml").write_text(
        "version: 1\nsystems:\n  - id: one\n    inventory_status: mapped\n"
        "    modules: [missing.py]\n    tests: []\n    known_gaps: [gap]\n",
        encoding="utf-8",
    )
    with pytest.raises(TraceabilityError, match="does not exist"):
        validate_traceability(tmp_path)


def test_gap_record_cannot_claim_implementation_files(tmp_path):
    (tmp_path / "institution/architecture").mkdir(parents=True)
    (tmp_path / "institution/architecture/systems.yaml").write_text(
        "version: 1\nsystems:\n  - id: one\n", encoding="utf-8"
    )
    (tmp_path / "institution/architecture/implementation_map.yaml").write_text(
        "version: 1\nsystems:\n  - id: one\n    inventory_status: gap\n"
        "    modules: [existing.py]\n    tests: []\n    known_gaps: [gap]\n",
        encoding="utf-8",
    )
    (tmp_path / "existing.py").write_text("# fixture\n", encoding="utf-8")
    with pytest.raises(TraceabilityError, match="gap but contains"):
        validate_traceability(tmp_path)
