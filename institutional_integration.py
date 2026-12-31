"""Cross-check institutional sectors, systems, layers, and implementation inventory.

This validator is read-only. A mapped source file is inventory evidence only;
it does not promote a capability maturity state.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import yaml

from institutional_registry import RegistryError, load_registry, validate_registry


def _load_implementation_map(root: Path) -> dict[str, Any]:
    path = root / "institution/architecture/implementation_map.yaml"
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RegistryError("institution/architecture/implementation_map.yaml: file not found") from exc
    except yaml.YAMLError as exc:
        raise RegistryError(f"implementation_map.yaml: invalid YAML ({exc})") from exc
    if not isinstance(value, dict):
        raise RegistryError("implementation_map.yaml must be a YAML mapping")
    if isinstance(value.get("version"), bool) or value.get("version") != 1:
        raise RegistryError("implementation_map.yaml.version must equal integer 1")
    return value


def _path_list(value: Any, label: str, errors: list[str]) -> list[str]:
    if not isinstance(value, list):
        errors.append(f"{label} must be a list")
        return []
    result: list[str] = []
    for index, item in enumerate(value):
        if not isinstance(item, str) or not item.strip():
            errors.append(f"{label}[{index}] must be a non-empty relative path")
            continue
        path = Path(item)
        if path.is_absolute() or ".." in path.parts or "\\" in item:
            errors.append(f"{label}[{index}] must be a safe repository-relative path")
            continue
        if item in result:
            errors.append(f"{label} contains duplicate path: {item}")
            continue
        result.append(item)
    return result


def validate_integration(root: str | Path = ".") -> dict[str, Any]:
    """Validate the complete sector -> system -> layer -> inventory crosswalk."""
    base = Path(root).resolve()
    registry = load_registry(base)
    validate_registry(registry)
    implementation = _load_implementation_map(base)
    errors: list[str] = []

    sectors = registry["sectors"].get("sectors", [])
    systems = registry["systems"].get("systems", [])
    layers = registry["layers"].get("layers", [])
    sector_ids = {item.get("id") for item in sectors if isinstance(item, dict)}
    layer_ids = {item.get("id") for item in layers if isinstance(item, dict)}
    system_by_id = {
        item.get("id"): item for item in systems
        if isinstance(item, dict) and isinstance(item.get("id"), str)
    }

    for system_id, system in system_by_id.items():
        sector = system.get("sector")
        if not isinstance(sector, str) or sector not in sector_ids:
            errors.append(f"system {system_id} references unknown or missing sector: {sector}")
        assigned_layers = system.get("layers")
        if not isinstance(assigned_layers, list) or not assigned_layers:
            errors.append(f"system {system_id} must declare at least one architecture layer")
            continue
        seen: set[str] = set()
        for layer in assigned_layers:
            if not isinstance(layer, str) or layer not in layer_ids:
                errors.append(f"system {system_id} references unknown layer: {layer}")
            elif layer in seen:
                errors.append(f"system {system_id} contains duplicate layer: {layer}")
            else:
                seen.add(layer)

    records = implementation.get("systems")
    if not isinstance(records, list):
        raise RegistryError("implementation_map.yaml.systems must be a list")

    inventory: dict[str, dict[str, Any]] = {}
    for index, record in enumerate(records):
        label = f"implementation_map.systems[{index}]"
        if not isinstance(record, dict):
            errors.append(f"{label} must be a mapping")
            continue
        system_id = record.get("id")
        if not isinstance(system_id, str) or system_id not in system_by_id:
            errors.append(f"{label} references unknown system: {system_id}")
            continue
        if system_id in inventory:
            errors.append(f"implementation_map contains duplicate system: {system_id}")
            continue
        inventory[system_id] = record

        status = record.get("inventory_status")
        if status not in ("mapped", "gap"):
            errors.append(f"implementation_map.{system_id}.inventory_status must be mapped or gap")
        modules = _path_list(record.get("modules"), f"{system_id}.modules", errors)
        tests = _path_list(record.get("tests"), f"{system_id}.tests", errors)
        gaps = record.get("known_gaps")
        if not isinstance(gaps, list) or not gaps or any(
            not isinstance(gap, str) or not gap.strip() for gap in gaps
        ):
            errors.append(f"implementation_map.{system_id}.known_gaps must contain explanatory text")
        if status == "mapped" and (not modules or not tests):
            errors.append(f"mapped system {system_id} must list at least one module and one test")
        if status == "gap" and (modules or tests):
            errors.append(f"gap system {system_id} must not claim mapped modules or tests")
        for kind, references in (("module", modules), ("test", tests)):
            for reference in references:
                if not (base / reference).is_file():
                    errors.append(
                        f"implementation_map.{system_id} references missing {kind} file: {reference}"
                    )

    missing = sorted(set(system_by_id) - set(inventory))
    extra = sorted(set(inventory) - set(system_by_id))
    if missing:
        errors.append("systems missing implementation inventory: " + ", ".join(missing))
    if extra:
        errors.append("implementation inventory contains unknown systems: " + ", ".join(extra))

    if errors:
        raise RegistryError("\n".join(errors))

    mapped = sum(item.get("inventory_status") == "mapped" for item in inventory.values())
    gaps = sum(item.get("inventory_status") == "gap" for item in inventory.values())
    module_count = sum(len(item.get("modules", [])) for item in inventory.values())
    test_count = sum(len(item.get("tests", [])) for item in inventory.values())
    return {
        "valid": True,
        "crosswalk": {
            "sectors": len(sector_ids),
            "systems": len(system_by_id),
            "layers": len(layer_ids),
            "systems_with_sector_and_layer_mapping": len(system_by_id),
        },
        "implementation_inventory": {
            "systems": len(inventory),
            "mapped": mapped,
            "gaps": gaps,
            "module_references": module_count,
            "test_references": test_count,
        },
        "limitations": [
            "Inventory mapping is not proof that referenced files pass or that a capability operates in production.",
            "Capability maturity remains controlled by capability_states.yaml and evidence review.",
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate GeoLink institutional integration crosswalks.")
    parser.add_argument("--root", default=".", help="Repository root (default: current directory)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    args = parser.parse_args(argv)
    try:
        report = validate_integration(args.root)
    except RegistryError as exc:
        if args.json:
            print(json.dumps({"valid": False, "errors": str(exc).splitlines()}, indent=2))
        else:
            print(f"Institutional integration validation failed:\n{exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        crosswalk = report["crosswalk"]
        inventory = report["implementation_inventory"]
        print("Institutional integration crosswalk: VALID")
        print(
            f"Sectors: {crosswalk['sectors']} | Systems: {crosswalk['systems']} | "
            f"Layers: {crosswalk['layers']}"
        )
        print(
            f"Inventory: {inventory['mapped']} mapped, {inventory['gaps']} explicit gaps | "
            f"Modules: {inventory['module_references']} | Tests: {inventory['test_references']}"
        )
        print("Note: structural validity does not prove runtime capability.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
