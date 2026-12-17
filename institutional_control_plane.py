"""Read-only institutional portfolio control plane and action planner.

The control plane composes architecture, capability evidence, dependency, and
repository-inventory registries into one deterministic snapshot. It does not
execute tasks, change maturity states, or mutate runtime services.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import yaml

from institutional_registry import RegistryError, load_registry, validate_registry
from institutional_traceability import TraceabilityError, validate_traceability


MATURITY_RANK = {
    "planned": 0,
    "designed": 1,
    "implemented": 2,
    "tested": 3,
    "verified": 4,
    "deprecated": -1,
}
MATURITY_TARGET = "tested"
SYSTEMS_FILE = "institution/architecture/systems.yaml"
DEPENDENCIES_FILE = "institution/architecture/dependencies.yaml"


class ControlPlaneError(ValueError):
    """Raised when source registries cannot produce a consistent portfolio snapshot."""


def _read_yaml(root: Path, relative: str) -> dict[str, Any]:
    try:
        with (root / relative).open("r", encoding="utf-8") as stream:
            value = yaml.safe_load(stream)
    except (OSError, yaml.YAMLError) as exc:
        raise ControlPlaneError(f"Cannot read {relative}: {exc}") from exc
    if not isinstance(value, dict):
        raise ControlPlaneError(f"{relative} must contain a YAML mapping")
    return value


def build_control_plane(root: str | Path = ".") -> dict[str, Any]:
    """Build an auditable snapshot and prioritized next-action queue."""
    base = Path(root).resolve()
    try:
        registry = validate_registry(load_registry(base))
        traceability = validate_traceability(base)
    except (RegistryError, TraceabilityError) as exc:
        raise ControlPlaneError(str(exc)) from exc

    systems_doc = _read_yaml(base, SYSTEMS_FILE)
    dependencies_doc = _read_yaml(base, DEPENDENCIES_FILE)
    systems = systems_doc.get("systems")
    dependencies = dependencies_doc.get("critical_dependencies")
    if not isinstance(systems, list) or not isinstance(dependencies, list):
        raise ControlPlaneError("Systems and critical_dependencies must be lists")

    capability_by_system = {
        item["system"]: item for item in registry["capabilities"]
    }
    inventory_by_system = {
        item["id"]: item for item in traceability["systems"]
    }
    priority_rank = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    system_by_id: dict[str, dict[str, Any]] = {}
    for item in systems:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise ControlPlaneError("Every system record must have a string id")
        if item["id"] in system_by_id:
            raise ControlPlaneError(f"Duplicate system id: {item['id']}")
        system_by_id[item["id"]] = item

    dependency_map: dict[str, list[str]] = {}
    for item in dependencies:
        if not isinstance(item, dict) or not isinstance(item.get("system"), str):
            raise ControlPlaneError("Every critical dependency record needs a system id")
        target = item["system"]
        values = item.get("depends_on")
        if target not in system_by_id or not isinstance(values, list):
            raise ControlPlaneError(f"Invalid critical dependency declaration for {target}")
        if target in dependency_map:
            raise ControlPlaneError(f"Duplicate critical dependency declaration for {target}")
        if any(not isinstance(value, str) or value not in system_by_id for value in values):
            raise ControlPlaneError(f"Unknown dependency in declaration for {target}")
        dependency_map[target] = values

    portfolio: list[dict[str, Any]] = []
    for system_id, system in system_by_id.items():
        capability = capability_by_system.get(system_id)
        inventory = inventory_by_system.get(system_id)
        if capability is None or inventory is None:
            raise ControlPlaneError(f"Missing capability or inventory record for {system_id}")
        state = capability["state"]
        inventory_status = inventory["inventory_status"]
        blockers = []
        for dependency_id in dependency_map.get(system_id, []):
            dependency_capability = capability_by_system.get(dependency_id)
            dependency_inventory = inventory_by_system.get(dependency_id)
            if dependency_capability is None or dependency_inventory is None:
                blockers.append({
                    "system": dependency_id,
                    "reason": "dependency evidence record missing",
                })
                continue
            dependency_state = dependency_capability["state"]
            if dependency_inventory["inventory_status"] == "gap":
                reason = "implementation not mapped"
            elif MATURITY_RANK.get(dependency_state, -1) < MATURITY_RANK[MATURITY_TARGET]:
                reason = f"maturity below {MATURITY_TARGET}: {dependency_state}"
            else:
                continue
            blockers.append({"system": dependency_id, "reason": reason})

        if inventory_status == "gap":
            recommended_action = "define scope, interface contract, owner, and first testable milestone"
        elif state == "designed":
            recommended_action = "review mapped modules, define acceptance criteria, and implement the smallest vertical slice"
        elif state == "implemented":
            recommended_action = "add commit-linked automated acceptance tests and record their environment"
        elif state == "tested":
            recommended_action = "collect operational assessment before any verified maturity claim"
        elif state == "verified":
            recommended_action = "monitor evidence freshness, regressions, and operational limitations"
        else:
            recommended_action = "review lifecycle status and document an explicit migration or retirement decision"

        priority = system.get("priority", "P3")
        if priority not in priority_rank:
            raise ControlPlaneError(f"Unknown priority for {system_id}: {priority}")
        portfolio.append({
            "id": system_id,
            "name": system.get("name", system_id),
            "priority": priority,
            "maturity": state,
            "inventory_status": inventory_status,
            "module_references": inventory["module_count"],
            "test_references": inventory["test_count"],
            "evidence_complete": capability["evidence_complete"],
            "critical_dependencies": dependency_map.get(system_id, []),
            "dependency_blockers": blockers,
            "recommended_action": recommended_action,
        })

    portfolio.sort(key=lambda item: (
        priority_rank[item["priority"]],
        -len(item["dependency_blockers"]),
        item["id"],
    ))

    maturity_counts: dict[str, int] = {}
    priority_counts: dict[str, int] = {}
    inventory_counts: dict[str, int] = {}
    for item in portfolio:
        maturity_counts[item["maturity"]] = maturity_counts.get(item["maturity"], 0) + 1
        priority_counts[item["priority"]] = priority_counts.get(item["priority"], 0) + 1
        inventory_counts[item["inventory_status"]] = inventory_counts.get(item["inventory_status"], 0) + 1

    critical_targets = [item for item in portfolio if item["priority"] == "P0"]
    action_queue = []
    for item in portfolio:
        if item["priority"] in {"P0", "P1"} or item["inventory_status"] == "gap":
            action_queue.append({
                "system": item["id"],
                "priority": item["priority"],
                "action": item["recommended_action"],
                "dependency_blockers": item["dependency_blockers"],
            })

    return {
        "schema_version": 1,
        "control_plane": "institutional_portfolio_snapshot",
        "source_validation": {
            "architecture_registry_valid": registry["valid"],
            "traceability_inventory_valid": traceability["valid"],
        },
        "portfolio": {
            "system_count": len(portfolio),
            "maturity_counts": dict(sorted(maturity_counts.items())),
            "priority_counts": dict(sorted(priority_counts.items())),
            "inventory_counts": dict(sorted(inventory_counts.items())),
            "systems_with_dependency_blockers": sum(bool(item["dependency_blockers"]) for item in portfolio),
            "p0_systems_below_tested": sum(
                MATURITY_RANK[item["maturity"]] < MATURITY_RANK[MATURITY_TARGET]
                for item in critical_targets
            ),
        },
        "action_queue": action_queue,
        "systems": portfolio,
        "interpretation": [
            "This is a deterministic planning snapshot, not a live runtime health monitor.",
            "Mapped files and test references are inventory pointers, not proof of correctness.",
            "Maturity is read from the source capability registry and is never promoted here.",
            "Dependency blockers are computed only for explicitly declared critical dependencies.",
            "No tasks are dispatched and no external services are called.",
        ],
    }


def render_markdown(report: dict[str, Any]) -> str:
    """Render a concise human-readable institutional portfolio report."""
    portfolio = report["portfolio"]
    lines = [
        "# Institutional Control Plane Snapshot",
        "",
        "> Deterministic planning snapshot. Not a live runtime monitor or capability certification.",
        "",
        "## Portfolio",
        "",
        f"- Systems: **{portfolio['system_count']}**",
        f"- Maturity: `{json.dumps(portfolio['maturity_counts'], sort_keys=True)}`",
        f"- Inventory: `{json.dumps(portfolio['inventory_counts'], sort_keys=True)}`",
        f"- Systems with critical dependency blockers: **{portfolio['systems_with_dependency_blockers']}**",
        f"- P0 systems below tested: **{portfolio['p0_systems_below_tested']}**",
        "",
        "## Prioritized system register",
        "",
        "| Priority | System | Maturity | Inventory | Blockers |",
        "|---|---|---|---|---:|",
    ]
    for item in report["systems"]:
        lines.append(
            f"| {item['priority']} | {item['id']} | {item['maturity']} | "
            f"{item['inventory_status']} | {len(item['dependency_blockers'])} |"
        )
    lines.extend(["", "## Next-action queue", ""])
    for index, item in enumerate(report["action_queue"], start=1):
        blockers = ", ".join(
            f"{entry['system']} ({entry['reason']})"
            for entry in item["dependency_blockers"]
        ) or "none recorded"
        lines.extend([
            f"{index}. **{item['priority']} — {item['system']}**",
            f"   - Action: {item['action']}",
            f"   - Critical dependency blockers: {blockers}",
        ])
    lines.extend(["", "## Interpretation and safeguards", ""])
    lines.extend(f"- {note}" for note in report["interpretation"])
    lines.append("")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the institutional portfolio control-plane snapshot.")
    parser.add_argument("--root", default=".", help="Repository root (default: current directory)")
    parser.add_argument("--format", choices=("json", "markdown"), default="markdown")
    parser.add_argument("--output", help="Optional output path; parent directories are created")
    args = parser.parse_args(argv)
    try:
        report = build_control_plane(args.root)
    except ControlPlaneError as exc:
        parser.error(str(exc))
    rendered = (
        json.dumps(report, indent=2, sort_keys=True) + "\n"
        if args.format == "json"
        else render_markdown(report)
    )
    if args.output:
        destination = Path(args.output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(rendered, encoding="utf-8")
    else:
        print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
