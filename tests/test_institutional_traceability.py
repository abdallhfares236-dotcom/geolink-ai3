from pathlib import Path

import pytest

from institutional_traceability import TraceabilityError, validate_traceability

ROOT = Path(__file__).resolve().parents[1]


def _write_fixture(root: Path, inventory: str) -> None:
    architecture = root / "institution/architecture"
    architecture.mkdir(parents=True)
    (architecture / "systems.yaml").write_text(
        "version: 1\nsystems:\n  - id: one\n", encoding="utf-8"
    )
    (architecture / "implementation_map.yaml").write_text(inventory, encoding="utf-8")


def test_mainline_inventory_covers_all_twenty_architecture_systems():
    report = validate_traceability(ROOT)
    assert report["valid"] is True
    assert report["inventory_only"] is True
    assert report["counts"]["systems"] == 20
    assert report["counts"]["mapped"] == 17
    assert report["counts"]["gaps"] == 3
    assert set(report["gap_systems"]) == {"multimodal", "robotics", "agi_future"}


def test_duplicate_inventory_system_is_rejected(tmp_path):
    _write_fixture(
        tmp_path,
        "version: 1\nsystems:\n"
        "  - id: one\n    inventory_status: mapped\n    modules: [module.py]\n    tests: []\n    known_gaps: [gap]\n"
        "  - id: one\n    inventory_status: mapped\n    modules: [module.py]\n    tests: []\n    known_gaps: [gap]\n",
    )
    (tmp_path / "module.py").write_text("# fixture\n", encoding="utf-8")
    with pytest.raises(TraceabilityError, match="duplicate inventory record"):
        validate_traceability(tmp_path)


def test_path_traversal_is_rejected(tmp_path):
    _write_fixture(
        tmp_path,
        "version: 1\nsystems:\n  - id: one\n    inventory_status: mapped\n"
        "    modules: [../outside.py]\n    tests: []\n    known_gaps: [gap]\n",
    )
    with pytest.raises(TraceabilityError, match="path traversal"):
        validate_traceability(tmp_path)


def test_missing_module_file_is_rejected(tmp_path):
    _write_fixture(
        tmp_path,
        "version: 1\nsystems:\n  - id: one\n    inventory_status: mapped\n"
        "    modules: [missing.py]\n    tests: []\n    known_gaps: [gap]\n",
    )
    with pytest.raises(TraceabilityError, match="does not exist"):
        validate_traceability(tmp_path)


def test_gap_record_cannot_claim_implementation_files(tmp_path):
    _write_fixture(
        tmp_path,
        "version: 1\nsystems:\n  - id: one\n    inventory_status: gap\n"
        "    modules: [existing.py]\n    tests: []\n    known_gaps: [gap]\n",
    )
    (tmp_path / "existing.py").write_text("# fixture\n", encoding="utf-8")
    with pytest.raises(TraceabilityError, match="gap but contains"):
        validate_traceability(tmp_path)


def test_non_string_inventory_state_is_rejected(tmp_path):
    _write_fixture(
        tmp_path,
        "version: 1\nsystems:\n  - id: one\n    inventory_status: [mapped]\n"
        "    modules: []\n    tests: []\n    known_gaps: [gap]\n",
    )
    with pytest.raises(TraceabilityError, match="inventory_status"):
        validate_traceability(tmp_path)
