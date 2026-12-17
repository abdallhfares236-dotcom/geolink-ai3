from copy import deepcopy
from pathlib import Path

import pytest

from institutional_registry import RegistryError, load_registry, validate_registry


ROOT = Path(__file__).resolve().parents[1]


def test_repository_registry_is_structurally_valid():
    report = validate_registry(load_registry(ROOT))
    assert report["valid"] is True
    assert report["counts"]["sectors"] == 8
    assert report["counts"]["systems"] == 20
    assert report["counts"]["layers"] == 12
    assert report["counts"]["capabilities"] == 20
    assert report["capability_states"] == {"designed": 20}


def test_unknown_dependency_is_rejected():
    documents = deepcopy(load_registry(ROOT))
    documents["dependencies"]["critical_dependencies"][0]["depends_on"].append("not_a_system")
    with pytest.raises(RegistryError, match="unknown system"):
        validate_registry(documents)


def test_dependency_cycle_is_rejected():
    documents = deepcopy(load_registry(ROOT))
    documents["dependencies"]["critical_dependencies"].append(
        {"system": "core_engineering", "depends_on": ["long_running_execution"]}
    )
    with pytest.raises(RegistryError, match="dependency cycle"):
        validate_registry(documents)


def test_duplicate_system_identifier_is_rejected():
    documents = deepcopy(load_registry(ROOT))
    documents["systems"]["systems"].append(
        deepcopy(documents["systems"]["systems"][0])
    )
    with pytest.raises(RegistryError, match="duplicate id"):
        validate_registry(documents)


def test_tested_capability_requires_complete_evidence():
    documents = deepcopy(load_registry(ROOT))
    documents["capabilities"]["capabilities"][0]["state"] = "tested"
    with pytest.raises(RegistryError, match="missing evidence"):
        validate_registry(documents)


def test_verified_capability_requires_operational_assessment():
    documents = deepcopy(load_registry(ROOT))
    evidence = {
        "commit_sha": "a" * 40,
        "acceptance_criteria": "All acceptance criteria passed",
        "test_or_assessment_reference": "CI run 123",
        "environment": "CI / Python 3.12",
        "result": "passed",
        "limitations": "CI only",
    }
    documents["capabilities"]["capabilities"][0].update(
        {"state": "verified", "evidence": evidence}
    )
    with pytest.raises(RegistryError, match="operational_assessment"):
        validate_registry(documents)


def test_invalid_yaml_or_missing_registry_file_is_reported(tmp_path):
    with pytest.raises(RegistryError, match="file not found"):
        load_registry(tmp_path)
