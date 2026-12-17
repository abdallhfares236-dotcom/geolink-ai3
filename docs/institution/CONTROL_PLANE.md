# Institutional Portfolio Control Plane v1

## Purpose

The control plane composes the institutional architecture registry, capability maturity records, critical dependency declarations, and repository traceability inventory into one deterministic portfolio snapshot.

It is the first decision-support layer for coordinating the institution's long-term engineering roadmap. It provides a prioritized register, explicit dependency blockers, and a proposed next-action queue.

## Run

```bash
python institutional_control_plane.py
python institutional_control_plane.py --format json
python institutional_control_plane.py --format markdown --output reports/institutional-control-plane.md
pytest -q tests/test_institutional_control_plane.py
```

## What it reports

- All twenty institutional systems, their priority, declared maturity, and repository inventory status.
- Counts by maturity, priority, and inventory status.
- Critical dependency blockers where prerequisite systems have not reached the `tested` maturity state or have an explicit inventory gap.
- A deterministic action queue emphasizing P0/P1 systems and explicit capability inventory gaps.
- Source-registry validation status and interpretation safeguards.

## Planning semantics

Priority comes from `systems.yaml`. Capability maturity comes only from `capabilities.yaml`. Implementation mapping comes only from `implementation_map.yaml`. Critical dependency relationships come only from `dependencies.yaml`.

The engine does not infer sector ownership because the current source registry does not yet define a canonical system-to-sector mapping. It does not invent dependencies for systems absent from the critical dependency register.

The action queue is a planning recommendation, not an execution queue. No task is dispatched, no agent is started, no external model or provider is called, and no source registry is modified.

## Safety and limitations

- This is a repository-derived snapshot, not live cloud/runtime health telemetry.
- A module path or test path is not proof of correctness or production readiness.
- A dependency blocker is a governance signal based on declared critical edges and recorded maturity; it does not prove a runtime outage.
- Capability maturity is never promoted by this engine.
- Human review remains required before implementation, release, or production promotion.

## Next evolution

The next control-plane increments should add explicit system-to-sector ownership, commit-linked test evidence ingestion, runtime health telemetry, owner/approval metadata, and durable task orchestration. Each increment must preserve source provenance and must not silently convert inventory into capability certification.
