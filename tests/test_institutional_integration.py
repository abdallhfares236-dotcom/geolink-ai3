from copy import deepcopy
from pathlib import Path

import pytest
import yaml

from institutional_registry import RegistryError
from institutional_integration import validate_integration


ROOT = Path(__file__).resolve().parents[1]


def _documents(tmp_path):
    import shutil
    shutil.copytree(ROOT / "institution", tmp_path / "institution")
    shutil.copy2(ROOT / "institutional_registry.py", tmp_path / "institutional_registry.py")
    inventory = yaml.safe_load(
        (tmp_path / "institution/architecture/implementation_map.yaml").read_text(encoding="utf-8")
    )
    for record in inventory["systems"]:
        for relative in record["modules"] + record["tests"]:
            source = ROOT / relative
            if source.is_file():
                destination = tmp_path / relative
                destination.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, destination)
    return tmp_path


def _write_yaml(root, relative, value):
    (root / relative).write_text(yaml.safe_dump(value, sort_keys=False), encoding="utf-8")


def test_repository_sector_system_layer_and_inventory_crosswalk_is_complete():
    report = validate_integration(ROOT)
    assert report["valid"] is True
    assert report["crosswalk"] == {
        "sectors": 8,
        "systems": 20,
        "layers": 12,
        "systems_with_sector_and_layer_mapping": 20,
    }
    assert report["implementation_inventory"]["systems"] == 20
    assert report["implementation_inventory"]["mapped"] == 17
    assert report["implementation_inventory"]["gaps"] == 3
    assert report["implementation_inventory"]["module_references"] > 0
    assert report["implementation_inventory"]["test_references"] > 0


def test_unknown_sector_is_rejected(tmp_path):
    root = _documents(tmp_path)
    path = root / "institution/architecture/systems.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["systems"][0]["sector"] = "not_a_sector"
    _write_yaml(root, "institution/architecture/systems.yaml", data)
    with pytest.raises(RegistryError, match="unknown or missing sector"):
        validate_integration(root)


def test_missing_or_unknown_layer_is_rejected(tmp_path):
    root = _documents(tmp_path)
    path = root / "institution/architecture/systems.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["systems"][0]["layers"] = ["not_a_layer"]
    _write_yaml(root, "institution/architecture/systems.yaml", data)
    with pytest.raises(RegistryError, match="unknown layer"):
        validate_integration(root)


def test_implementation_inventory_must_cover_every_system_once(tmp_path):
    root = _documents(tmp_path)
    path = root / "institution/architecture/implementation_map.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["systems"].pop()
    _write_yaml(root, "institution/architecture/implementation_map.yaml", data)
    with pytest.raises(RegistryError, match="missing implementation inventory"):
        validate_integration(root)


def test_mapped_system_requires_module_and_test_references(tmp_path):
    root = _documents(tmp_path)
    path = root / "institution/architecture/implementation_map.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    mapped = next(item for item in data["systems"] if item["inventory_status"] == "mapped")
    mapped["tests"] = []
    _write_yaml(root, "institution/architecture/implementation_map.yaml", data)
    with pytest.raises(RegistryError, match="must list at least one module and one test"):
        validate_integration(root)


def test_inventory_paths_must_be_safe_repository_relative_paths(tmp_path):
    root = _documents(tmp_path)
    path = root / "institution/architecture/implementation_map.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    mapped = next(item for item in data["systems"] if item["inventory_status"] == "mapped")
    mapped["modules"] = ["../outside.py"]
    _write_yaml(root, "institution/architecture/implementation_map.yaml", data)
    with pytest.raises(RegistryError, match="safe repository-relative path"):
        validate_integration(root)


def test_gap_system_cannot_claim_implementation_files(tmp_path):
    root = _documents(tmp_path)
    path = root / "institution/architecture/implementation_map.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    gap = next(item for item in data["systems"] if item["inventory_status"] == "gap")
    gap["modules"] = ["imaginary.py"]
    _write_yaml(root, "institution/architecture/implementation_map.yaml", data)
    with pytest.raises(RegistryError, match="must not claim mapped modules or tests"):
        validate_integration(root)

 
def test_duplicate_inventory_record_is_rejected(tmp_path):
    root = _documents(tmp_path)
    path = root / "institution/architecture/implementation_map.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["systems"].append(dict(data["systems"][0]))
    _write_yaml(root, "institution/architecture/implementation_map.yaml", data)
    with pytest.raises(RegistryError, match="duplicate system"):
        validate_integration(root)


def test_unknown_inventory_status_is_rejected(tmp_path):
    root = _documents(tmp_path)
    path = root / "institution/architecture/implementation_map.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    data["systems"][0]["inventory_status"] = "complete"
    _write_yaml(root, "institution/architecture/implementation_map.yaml", data)
    with pytest.raises(RegistryError, match="must be mapped or gap"):
        validate_integration(root)


def test_missing_module_reference_is_rejected(tmp_path):
    root = _documents(tmp_path)
    path = root / "institution/architecture/implementation_map.yaml"
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    mapped = next(item for item in data["systems"] if item["inventory_status"] == "mapped")
    mapped["modules"] = ["missing_runtime_module.py"]
    _write_yaml(root, "institution/architecture/implementation_map.yaml", data)
    with pytest.raises(RegistryError, match="references missing module file"):
        validate_integration(root)
