"""Validate repository-level traceability for institutional architecture systems.

This is an inventory checker, not a runtime capability verifier. File references
and tests are evidence pointers only; they do not prove that a capability works.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml


SYSTEMS_FILE = "institution/architecture/systems.yaml"
MAP_FILE = "institution/architecture/implementation_map.yaml"
ALLOWED_INVENTORY_STATES = {"mapped", "gap"}


class TraceabilityError(ValueError):
    """Raised when the implementation inventory is malformed or points to missing files."""


def _load_yaml(path: Path, label: str) -> dict[str, Any]:
    try:
        with path.open("r", encoding="utf-8") as stream:
            value = yaml.safe_load(stream)
    except FileNotFoundError as exc:
        raise TraceabilityError(f"{label}: file not found") from exc
    except yaml.YAMLError as exc:
        raise TraceabilityError(f"{label}: invalid YAML ({exc})") from exc
    if not isinstance(value, dict):
        raise TraceabilityError(f"{label}: document must be a mapping")
    return value


def _safe_file_reference(root: Path, value: Any, label: str, errors: list[str]) -> None:
    if not isinstance(value, str) or not value.strip():
        errors.append(f"{label} must be a non-empty relative file path")
        return
    candidate = Path(value)
    if candidate.is_absolute() or ".." in candidate.parts:
        errors.append(f"{label} must not escape the repository root: {value}")
        return
    resolved = (root / candidate).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError:
        errors.append(f"{label} must remain inside the repository root: {value}")
        return
    if not resolved.is_file():
        errors.append(f"{label} references missing file: {value}")


def validate_traceability(root: str | Path = ".", inventory: dict[str, Any] | None = None) -> dict[str, Any]:
    """Validate one-to-one system inventory and all repository file references."""
    base = Path(root).resolve()
    systems_doc = _load_yaml(base / SYSTEMS_FILE, SYSTEMS_FILE)
    map_doc = inventory if inventory is not None else _load_yaml(base / MAP_FILE, MAP_FILE)
    errors: list[str] = []

    for label, document in (("systems", systems_doc), ("implementation_map", map_doc)):
        version = document.get("version")
        if isinstance(version, bool) or version != 1:
            errors.append(f"{label}.version must equal integer 1")

    system_records = systems_doc.get("systems")
    if not isinstance(system_records, list):
        raise TraceabilityError("systems.systems must be a list")
    known_systems: set[str] = set()
    for index, record in enumerate(system_records):
        if not isinstance(record, dict) or not isinstance(record.get("id"), str):
            errors.append(f"systems.systems[{index}] must contain a string id")
            continue
        if record["id"] in known_systems:
            errors.append(f"systems contains duplicate id: {record['id']}")
        known_systems.add(record["id"])

    records = map_doc.get("systems")
    if not isinstance(records, list):
        raise TraceabilityError("implementation_map.systems must be a list")

    mapped: set[str] = set()
    gaps: set[str] = set()
    seen: set[str] = set()
    normalized: list[dict[str, Any]] = []

    for index, record in enumerate(records):
        label = f"implementation_map.systems[{index}]"
        if not isinstance(record, dict):
            errors.append(f"{label} must be a mapping")
            continue
        system_id = record.get("id")
        if not isinstance(system_id, str) or system_id not in known_systems:
            errors.append(f"{label} references unknown system: {system_id}")
            continue
        if system_id in seen:
            errors.append(f"implementation_map contains duplicate system: {system_id}")
            continue
        seen.add(system_id)

        status = record.get("inventory_status")
        if not isinstance(status, str) or status not in ALLOWED_INVENTORY_STATES:
            errors.append(f"{label}.inventory_status must be one of {sorted(ALLOWED_INVENTORY_STATES)}")
            continue
        modules = record.get("modules")
        tests = record.get("tests")
        known_gaps = record.get("known_gaps")
        if not isinstance(modules, list) or not isinstance(tests, list):
            errors.append(f"{label}.modules and tests must be lists")
            continue
        if not isinstance(known_gaps, list) or not all(isinstance(item, str) and item.strip() for item in known_gaps):
            errors.append(f"{label}.known_gaps must be a list of non-empty strings")
            continue
        if status == "mapped":
            if not modules:
                errors.append(f"{label} is mapped but has no module references")
            mapped.add(system_id)
        else:
            if modules or tests:
                errors.append(f"{label} is a gap but contains module or test references")
            gaps.add(system_id)

        for item_index, module in enumerate(modules):
            _safe_file_reference(base, module, f"{label}.modules[{item_index}]", errors)
        for item_index, test in enumerate(tests):
            _safe_file_reference(base, test, f"{label}.tests[{item_index}]", errors)
        normalized.append({
            "id": system_id,
            "inventory_status": status,
            "module_count": len(modules),
            "test_count": len(tests),
            "known_gaps": known_gaps,
        })

    missing = sorted(known_systems - seen)
    extra = sorted(seen - known_systems)
    if missing:
        errors.append("implementation_map is missing systems: " + ", ".join(missing))
    if extra:
        errors.append("implementation_map contains unknown systems: " + ", ".join(extra))
    if errors:
        raise TraceabilityError("\n".join(errors))

    return {
        "valid": True,
        "inventory_only": True,
        "counts": {
            "systems": len(known_systems),
            "mapped": len(mapped),
            "gaps": len(gaps),
            "module_references": sum(item["module_count"] for item in normalized),
            "test_references": sum(item["test_count"] for item in normalized),
        },
        "mapped_systems": sorted(mapped),
        "gap_systems": sorted(gaps),
        "systems": sorted(normalized, key=lambda item: item["id"]),
        "limitations": [
            "File presence is not proof of implementation correctness.",
            "Referenced tests are pointers; this report does not execute them.",
            "No capability maturity state is promoted by this inventory.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate institutional runtime traceability inventory.")
    parser.add_argument("--root", default=".", help="Repository root (default: current directory)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = parser.parse_args(argv)
    try:
        report = validate_traceability(args.root)
    except TraceabilityError as exc:
        if args.json:
            print(json.dumps({"valid": False, "errors": str(exc).splitlines()}, indent=2))
        else:
            print(f"Traceability validation failed:\n{exc}")
        return 1
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        counts = report["counts"]
        print("Institutional traceability inventory: VALID")
        print(
            f"Systems: {counts['systems']} | Mapped: {counts['mapped']} | "
            f"Gaps: {counts['gaps']} | Module refs: {counts['module_references']} | "
            f"Test refs: {counts['test_references']}"
        )
        print("Inventory only: no runtime capability is certified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
