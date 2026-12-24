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
    assert report["coverage"] == {
        "systems_without_capability_record": [],
        "systems_with_capability_record": 20,
    }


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


def test_tested_capability_requires_a_well_formed_commit_sha():
    documents = deepcopy(load_registry(ROOT))
    documents["capabilities"]["capabilities"][0].update({
        "state": "tested",
        "evidence": {
            "commit_sha": "not-a-commit",
            "acceptance_criteria": "All acceptance criteria passed",
            "test_or_assessment_reference": "CI run 123",
            "environment": "CI / Python 3.12",
            "result": "passed",
            "limitations": "CI only",
        },
    })
    with pytest.raises(RegistryError, match="40- or 64-character"):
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


def test_dependency_cannot_reference_itself():
    documents = deepcopy(load_registry(ROOT))
    documents["dependencies"]["critical_dependencies"][0]["depends_on"].append(
        documents["dependencies"]["critical_dependencies"][0]["system"]
    )
    with pytest.raises(RegistryError, match="cannot depend on itself"):
        validate_registry(documents)


def test_duplicate_dependency_edge_is_rejected():
    documents = deepcopy(load_registry(ROOT))
    dependencies = documents["dependencies"]["critical_dependencies"][0]["depends_on"]
    dependencies.append(dependencies[0])
    with pytest.raises(RegistryError, match="duplicate edge"):
        validate_registry(documents)


def test_duplicate_dependency_declaration_is_rejected():
    documents = deepcopy(load_registry(ROOT))
    documents["dependencies"]["critical_dependencies"].append(
        deepcopy(documents["dependencies"]["critical_dependencies"][0])
    )
    with pytest.raises(RegistryError, match="duplicate declaration"):
        validate_registry(documents)


def test_unknown_capability_state_is_rejected():
    documents = deepcopy(load_registry(ROOT))
    documents["capabilities"]["capabilities"][0]["state"] = "magically_complete"
    with pytest.raises(RegistryError, match="unknown state"):
        validate_registry(documents)


def test_boolean_registry_version_is_not_accepted_as_integer_one():
    documents = deepcopy(load_registry(ROOT))
    documents["systems"]["version"] = True
    with pytest.raises(RegistryError, match="version must equal integer 1"):
        validate_registry(documents)


def test_unhashable_dependency_reference_is_reported_not_crashed():
    documents = deepcopy(load_registry(ROOT))
    documents["dependencies"]["critical_dependencies"][0]["depends_on"].append(
        {"unexpected": "mapping"}
    )
    with pytest.raises(RegistryError, match="unknown system"):
        validate_registry(documents)
