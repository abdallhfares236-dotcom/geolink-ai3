"""Validate repository file traceability without certifying runtime maturity."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml

SYSTEMS_FILE = "institution/architecture/systems.yaml"
MAP_FILE = "institution/architecture/implementation_map.yaml"
ALLOWED_STATES = {"mapped", "gap"}


class TraceabilityError(ValueError):
    """Raised when architecture coverage or a referenced repository path is invalid."""


def _load(path: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise TraceabilityError(f"cannot load {path.as_posix()}: {type(exc).__name__}") from exc
    if not isinstance(value, dict):
        raise TraceabilityError(f"{path.as_posix()} must contain a YAML mapping")
    return value


def _validate_path(root: Path, raw: Any, label: str, errors: list[str]) -> None:
    if not isinstance(raw, str) or not raw.strip():
        errors.append(f"{label}: path must be a non-empty string")
        return
    candidate = Path(raw)
    if candidate.is_absolute() or ".." in candidate.parts:
        errors.append(f"{label}: path traversal is forbidden")
        return
    resolved = (root / candidate).resolve()
    try:
        resolved.relative_to(root.resolve())
    except ValueError:
        errors.append(f"{label}: resolved path escapes repository root")
        return
    if not resolved.is_file():
        errors.append(f"{label}: referenced file does not exist: {raw}")


def validate_traceability(root: str | Path = ".") -> dict[str, Any]:
    base = Path(root).resolve()
    systems_doc = _load(base / SYSTEMS_FILE)
    map_doc = _load(base / MAP_FILE)
    errors: list[str] = []

    for label, doc in (("systems", systems_doc), ("implementation_map", map_doc)):
        if isinstance(doc.get("version"), bool) or doc.get("version") != 1:
            errors.append(f"{label}.version must equal integer 1")

    source_systems = systems_doc.get("systems")
    records = map_doc.get("systems")
    if not isinstance(source_systems, list) or not isinstance(records, list):
        raise TraceabilityError("systems and implementation_map must each contain a systems list")

    known: set[str] = set()
    for index, item in enumerate(source_systems):
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            errors.append(f"systems[{index}] must contain a string id")
            continue
        if item["id"] in known:
            errors.append(f"duplicate architecture system: {item['id']}")
        known.add(item["id"])

    seen: set[str] = set()
    mapped: set[str] = set()
    gaps: set[str] = set()
    module_count = 0
    test_count = 0
    for index, item in enumerate(records):
        label = f"implementation_map.systems[{index}]"
        if not isinstance(item, dict):
            errors.append(f"{label} must be a mapping")
            continue
        system_id = item.get("id")
        if not isinstance(system_id, str) or system_id not in known:
            errors.append(f"{label} references unknown system: {system_id}")
            continue
        if system_id in seen:
            errors.append(f"duplicate inventory record: {system_id}")
            continue
        seen.add(system_id)

        state = item.get("inventory_status")
        modules, tests, notes = item.get("modules"), item.get("tests"), item.get("known_gaps")
        if not isinstance(state, str) or state not in ALLOWED_STATES:
            errors.append(f"{label}.inventory_status must be mapped or gap")
            continue
        if not isinstance(modules, list) or not isinstance(tests, list):
            errors.append(f"{label}.modules and tests must be lists")
            continue
        if not isinstance(notes, list) or not all(isinstance(note, str) and note.strip() for note in notes):
            errors.append(f"{label}.known_gaps must contain non-empty strings")
            continue
        if state == "mapped":
            if not modules:
                errors.append(f"{label} is mapped but has no module references")
            mapped.add(system_id)
        else:
            if modules or tests:
                errors.append(f"{label} is a gap but contains file references")
            gaps.add(system_id)
        for position, path in enumerate(modules):
            _validate_path(base, path, f"{label}.modules[{position}]", errors)
        for position, path in enumerate(tests):
            _validate_path(base, path, f"{label}.tests[{position}]", errors)
        module_count += len(modules)
        test_count += len(tests)

    missing = sorted(known - seen)
    unknown = sorted(seen - known)
    if missing:
        errors.append("inventory missing systems: " + ", ".join(missing))
    if unknown:
        errors.append("inventory has unknown systems: " + ", ".join(unknown))
    if errors:
        raise TraceabilityError("\n".join(errors))

    return {
        "valid": True,
        "inventory_only": True,
        "counts": {"systems": len(known), "mapped": len(mapped), "gaps": len(gaps),
                   "module_references": module_count, "test_references": test_count},
        "mapped_systems": sorted(mapped),
        "gap_systems": sorted(gaps),
        "limitations": [
            "File presence does not prove correctness or completeness.",
            "Referenced tests are not executed by this inventory validator.",
            "No capability maturity or production status is promoted.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate institutional repository traceability.")
    parser.add_argument("--root", default=".")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = validate_traceability(args.root)
    except TraceabilityError as exc:
        print(json.dumps({"valid": False, "errors": str(exc).splitlines()}, indent=2) if args.json
              else f"Traceability validation failed:\n{exc}")
        return 1
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        counts = report["counts"]
        print(f"Traceability inventory valid: {counts['mapped']} mapped / {counts['gaps']} gaps / {counts['systems']} systems")
        print("Inventory only: no runtime capability is certified.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
