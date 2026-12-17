from copy import deepcopy
from pathlib import Path

import pytest

from institutional_traceability import TraceabilityError, validate_traceability


ROOT = Path(__file__).resolve().parents[1]


def _inventory():
    import yaml

    with (ROOT / "institution/architecture/implementation_map.yaml").open("r", encoding="utf-8") as stream:
        return yaml.safe_load(stream)


def test_repository_traceability_inventory_is_complete_and_valid():
    report = validate_traceability(ROOT)
    assert report["valid"] is True
    assert report["inventory_only"] is True
    assert report["counts"]["systems"] == 20
    assert report["counts"]["mapped"] == 17
    assert report["counts"]["gaps"] == 3
    assert set(report["gap_systems"]) == {"multimodal", "robotics", "agi_future"}


def test_unknown_system_is_rejected():
    inventory = deepcopy(_inventory())
    inventory["systems"][0]["id"] = "not_a_system"
    with pytest.raises(TraceabilityError, match="unknown system"):
        validate_traceability(ROOT, inventory)


def test_duplicate_system_mapping_is_rejected():
    inventory = deepcopy(_inventory())
    inventory["systems"].append(deepcopy(inventory["systems"][0]))
    with pytest.raises(TraceabilityError, match="duplicate system"):
        validate_traceability(ROOT, inventory)


def test_missing_system_mapping_is_rejected():
    inventory = deepcopy(_inventory())
    inventory["systems"].pop()
    with pytest.raises(TraceabilityError, match="missing systems"):
        validate_traceability(ROOT, inventory)


def test_missing_module_reference_is_rejected():
    inventory = deepcopy(_inventory())
    inventory["systems"][0]["modules"] = ["does_not_exist.py"]
    with pytest.raises(TraceabilityError, match="missing file"):
        validate_traceability(ROOT, inventory)


def test_path_traversal_reference_is_rejected():
    inventory = deepcopy(_inventory())
    inventory["systems"][0]["modules"] = ["../outside.py"]
    with pytest.raises(TraceabilityError, match="must not escape"):
        validate_traceability(ROOT, inventory)


def test_gap_cannot_claim_module_or_test_references():
    inventory = deepcopy(_inventory())
    gap = next(item for item in inventory["systems"] if item["inventory_status"] == "gap")
    gap["modules"] = ["app.py"]
    with pytest.raises(TraceabilityError, match="is a gap but contains"):
        validate_traceability(ROOT, inventory)


def test_mapped_system_requires_module_reference():
    inventory = deepcopy(_inventory())
    mapped = next(item for item in inventory["systems"] if item["inventory_status"] == "mapped")
    mapped["modules"] = []
    with pytest.raises(TraceabilityError, match="mapped but has no module"):
        validate_traceability(ROOT, inventory)


def test_unknown_inventory_status_is_rejected():
    inventory = deepcopy(_inventory())
    inventory["systems"][0]["inventory_status"] = "implemented"
    with pytest.raises(TraceabilityError, match="inventory_status"):
        validate_traceability(ROOT, inventory)
