"""Validate and report the machine-readable institutional architecture registry.

This module is deliberately read-only: it never edits registry files or runtime state.
Requires PyYAML (declared in requirements.txt).
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

REGISTRY_FILES = {
    "sectors": "institution/architecture/sectors.yaml",
    "systems": "institution/architecture/systems.yaml",
    "layers": "institution/architecture/layers.yaml",
    "dependencies": "institution/architecture/dependencies.yaml",
    "states": "institution/architecture/capability_states.yaml",
    "capabilities": "institution/architecture/capabilities.yaml",
}
_COMMIT_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
EVIDENCE_FIELDS = (
    "commit_sha",
    "acceptance_criteria",
    "test_or_assessment_reference",
    "environment",
    "result",
    "limitations",
)


class RegistryError(ValueError):
    """Raised when the institutional registry is malformed or inconsistent."""


def load_registry(root: str | Path = ".") -> dict[str, Any]:
    """Load all registry YAML documents beneath root."""
    base = Path(root).resolve()
    documents: dict[str, Any] = {}
    errors: list[str] = []
    for key, relative_path in REGISTRY_FILES.items():
        path = base / relative_path
        try:
            with path.open("r", encoding="utf-8") as stream:
                value = yaml.safe_load(stream)
        except FileNotFoundError:
            errors.append(f"{relative_path}: file not found")
            continue
        except yaml.YAMLError as exc:
            errors.append(f"{relative_path}: invalid YAML ({exc})")
            continue
        if not isinstance(value, dict):
            errors.append(f"{relative_path}: document must be a YAML mapping")
            continue
        documents[key] = value
    if errors:
        raise RegistryError("\n".join(errors))
    return documents


def _records(document: dict[str, Any], key: str, label: str, errors: list[str]) -> list[dict[str, Any]]:
    value = document.get(key)
    if not isinstance(value, list):
        errors.append(f"{label}.{key} must be a list")
        return []
    records: list[dict[str, Any]] = []
    for index, item in enumerate(value):
        if not isinstance(item, dict):
            errors.append(f"{label}.{key}[{index}] must be a mapping")
        else:
            records.append(item)
    return records


def _index(records: list[dict[str, Any]], label: str, errors: list[str]) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}
    numbers: set[int] = set()
    for index, record in enumerate(records):
        identifier = record.get("id")
        if not isinstance(identifier, str) or not identifier.strip():
            errors.append(f"{label}[{index}] has no non-empty id")
            continue
        if identifier in result:
            errors.append(f"{label} contains duplicate id: {identifier}")
            continue
        result[identifier] = record
        number = record.get("number")
        if number is not None:
            if isinstance(number, bool) or not isinstance(number, int) or number < 1:
                errors.append(f"{label}.{identifier}.number must be a positive integer")
            elif number in numbers:
                errors.append(f"{label} contains duplicate number: {number}")
            else:
                numbers.add(number)
    return result


def _check_acyclic(graph: dict[str, set[str]], errors: list[str]) -> None:
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(node: str, trail: list[str]) -> None:
        if node in visiting:
            start = trail.index(node) if node in trail else 0
            errors.append("dependency cycle: " + " -> ".join(trail[start:] + [node]))
            return
        if node in visited:
            return
        visiting.add(node)
        for dependency in sorted(graph.get(node, set())):
            visit(dependency, trail + [node])
        visiting.remove(node)
        visited.add(node)

    for node in sorted(graph):
        visit(node, [])


def validate_registry(documents: dict[str, Any]) -> dict[str, Any]:
    """Validate registry schemas, references, dependency direction, and evidence gates."""
    errors: list[str] = []
    for name in REGISTRY_FILES:
        document = documents.get(name)
        if not isinstance(document, dict):
            errors.append(f"{name} document must be a mapping")
            continue
        version = document.get("version")
        if isinstance(version, bool) or version != 1:
            errors.append(f"{name}.version must equal integer 1")

    sectors = _index(_records(documents.get("sectors", {}), "sectors", "sectors", errors), "sectors", errors)
    systems = _index(_records(documents.get("systems", {}), "systems", "systems", errors), "systems", errors)
    layers = _index(_records(documents.get("layers", {}), "layers", "layers", errors), "layers", errors)
    states = _index(_records(documents.get("states", {}), "states", "states", errors), "states", errors)
    capabilities = _index(
        _records(documents.get("capabilities", {}), "capabilities", "capabilities", errors),
        "capabilities", errors,
    )

    graph = {identifier: set() for identifier in systems}
    dependency_records = _records(
        documents.get("dependencies", {}), "critical_dependencies", "dependencies", errors
    )
    declared_systems: set[str] = set()
    for index, record in enumerate(dependency_records):
        system = record.get("system")
        if not isinstance(system, str) or system not in systems:
            errors.append(f"dependencies.critical_dependencies[{index}] references unknown system: {system}")
            continue
        if system in declared_systems:
            errors.append(f"dependencies contains duplicate declaration for system: {system}")
            continue
        declared_systems.add(system)

        dependencies = record.get("depends_on")
        if not isinstance(dependencies, list):
            errors.append(f"dependencies for {system} must be a list")
            continue
        seen_dependencies: set[str] = set()
        for dependency in dependencies:
            if not isinstance(dependency, str) or dependency not in systems:
                errors.append(f"dependencies for {system} reference unknown system: {dependency}")
                continue
            if dependency == system:
                errors.append(f"system {system} cannot depend on itself")
                continue
            if dependency in seen_dependencies:
                errors.append(f"dependencies for {system} contain duplicate edge: {dependency}")
                continue
            seen_dependencies.add(dependency)
            graph[system].add(dependency)
    _check_acyclic(graph, errors)

    for capability_id, capability in capabilities.items():
        system_id = capability.get("system")
        if not isinstance(system_id, str) or system_id not in systems:
            errors.append(f"capability {capability_id} references unknown system: {system_id}")
        state_id = capability.get("state")
        if not isinstance(state_id, str) or state_id not in states:
            errors.append(f"capability {capability_id} has unknown state: {state_id}")
            continue
        evidence = capability.get("evidence", {})
        if not isinstance(evidence, dict):
            errors.append(f"capability {capability_id}.evidence must be a mapping")
            continue
        if state_id in {"tested", "verified"}:
            missing = [
                field for field in EVIDENCE_FIELDS
                if not isinstance(evidence.get(field), str) or not evidence[field].strip()
            ]
            if missing:
                errors.append(
                    f"capability {capability_id} cannot be {state_id}; missing evidence: "
                    + ", ".join(missing)
                )
            commit_sha = evidence.get("commit_sha")
            if not isinstance(commit_sha, str) or not _COMMIT_SHA.fullmatch(commit_sha):
                errors.append(
                    f"capability {capability_id} evidence commit_sha must be a 40- or 64-character lowercase hexadecimal hash"
                )
        if state_id == "verified" and not evidence.get("operational_assessment"):
            errors.append(f"capability {capability_id} cannot be verified without operational_assessment")

    if errors:
        raise RegistryError("\n".join(errors))

    state_counts = Counter(item.get("state") for item in capabilities.values())
    systems_without_capability = sorted(set(systems) - {
        item.get("system") for item in capabilities.values() if isinstance(item.get("system"), str)
    })
    return {
        "valid": True,
        "registry_version": 1,
        "counts": {
            "sectors": len(sectors),
            "systems": len(systems),
            "layers": len(layers),
            "dependency_edges": sum(len(items) for items in graph.values()),
            "capabilities": len(capabilities),
        },
        "coverage": {
            "systems_without_capability_record": systems_without_capability,
            "systems_with_capability_record": len(systems) - len(systems_without_capability),
        },
        "capability_states": dict(sorted(state_counts.items())),
        "capabilities": [
            {
                "id": identifier,
                "system": item["system"],
                "state": item["state"],
                "evidence_complete": (
                    all(item.get("evidence", {}).get(field) for field in EVIDENCE_FIELDS)
                    and (item["state"] != "verified" or bool(item.get("evidence", {}).get("operational_assessment")))
                ),
            }
            for identifier, item in sorted(capabilities.items())
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate the GeoLink institutional architecture registry.")
    parser.add_argument("--root", default=".", help="Repository root (default: current directory)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = parser.parse_args(argv)
    try:
        report = validate_registry(load_registry(args.root))
    except RegistryError as exc:
        if args.json:
            print(json.dumps({"valid": False, "errors": str(exc).splitlines()}, indent=2))
        else:
            print(f"Registry validation failed:\n{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        counts = report["counts"]
        coverage = report["coverage"]
        print("Institutional registry: VALID")
        print(
            f"Sectors: {counts['sectors']} | Systems: {counts['systems']} | "
            f"Layers: {counts['layers']} | Dependencies: {counts['dependency_edges']}"
        )
        print(
            f"Capability coverage: {coverage['systems_with_capability_record']}/"
            f"{counts['systems']} systems"
        )
        print(f"Capability states: {report['capability_states'] or 'no capability entries'}")
        print("Note: registry validity proves structural consistency, not runtime capability.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
