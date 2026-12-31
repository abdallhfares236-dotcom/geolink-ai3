# Institutional Integration Contract

## Purpose and authority

This contract makes the institutional architecture crosswalk machine-checkable. The
machine-readable registries are authoritative for the relationship between sectors,
systems, logical layers, and the repository's implementation inventory:

- `sectors.yaml`: the eight institutional sectors.
- `systems.yaml`: each system's single primary sector and one or more logical layers.
- `layers.yaml`: the twelve logical architecture layers.
- `dependencies.yaml`: directed system dependencies; cycles are rejected by the registry validator.
- `implementation_map.yaml`: repository modules, tests, and known gaps for each system.
- `capabilities.yaml` and `capability_states.yaml`: maturity state and evidence policy.

The architecture remains a logical modular system. This mapping does not require one
service or deployment per sector, system, or layer.

## Required crosswalk invariants

1. Every system has exactly one known primary sector.
2. Every system maps to at least one known logical layer.
3. Every system appears exactly once in the implementation inventory.
4. A `mapped` inventory record lists at least one module and one test reference.
5. A `gap` inventory record lists no module or test references and explains the gap.
6. All module and test references must resolve to existing repository files and use safe
   repository-relative paths; absolute paths, parent traversal, and duplicate references
   within a record are rejected.
7. Every inventory record retains explicit known gaps. A mapped system may still have
   important missing capabilities.
8. Inventory state never promotes capability maturity. A listed file is not proof of
   a passing test, a verified feature, or production operation.

## Runtime integration boundaries

The system dependency graph is a planning and review aid, not permission to bypass
runtime contracts. Cross-layer execution must preserve these invariants:

- Identity and authorization are checked at the execution boundary.
- Model/provider adapters do not define institutional policy.
- Task approval is scoped to the exact task, provider, and model.
- Queue ownership, lease fencing, and idempotency remain enforced by the durable
  execution layer.
- Memory and evidence writes preserve provenance and append-only audit guarantees.
- Cancellation and stale-owner rejection must be tested at process boundaries, not
  inferred from in-process locks.
- Sensitive operations remain subject to trusted approvals and budget policy.

## Validation

Run:

```bash
python institutional_registry.py --json
python institutional_integration.py --json
pytest -q tests/test_institutional_registry.py tests/test_institutional_integration.py
```

The integration validator checks structural relationships and inventory consistency.
It does not claim that referenced modules execute successfully, that listed tests pass,
that migrations were applied to production, or that the institution is continuously
operational. Those claims require commit-linked test and environment evidence under
the capability maturity policy.
