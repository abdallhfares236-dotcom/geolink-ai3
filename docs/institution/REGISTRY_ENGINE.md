# Institutional Architecture Registry Engine

## Purpose

`institutional_registry.py` is a read-only validator and reporter for the machine-readable institutional architecture records. It makes the architecture queryable and checks internal consistency before future automation consumes it.

## Run

```bash
python -m pip install -r requirements.txt
python institutional_registry.py
python institutional_registry.py --json
pytest -q tests/test_institutional_registry.py
```

Use `--root PATH` to validate another checked-out repository directory.

## Validation performed

- Loads the sector, system, layer, dependency, maturity-state, and capability YAML documents.
- Checks integer registry versions, mapping/list shapes, unique identifiers, and unique positive sequence numbers.
- Checks that dependency edges and capability-to-system references point to known systems.
- Rejects duplicate dependency declarations, duplicate edges, and self-dependencies.
- Detects dependency cycles.
- Rejects unknown capability maturity states.
- Enforces evidence requirements before a capability may be marked `tested` or `verified`.
- Requires a separate operational assessment for `verified`.
- Reports system-to-capability record coverage in the machine-readable report.

## Maturity policy

The initial `capabilities.yaml` records all twenty institutional systems as `designed`: this means the institutional blueprint defines their intended architecture. It does not claim that the corresponding runtime implementations exist or work.

The engine intentionally does not promote states automatically. Evidence must be reviewed and entered explicitly. A passing registry check means only that the records are structurally consistent; it is not proof of runtime correctness, security, or production readiness.

## Design constraints

- Read-only: no database, network, provider, Git, or runtime mutation.
- Deterministic JSON output suitable for CI and later dashboards.
- Standard validation errors return a non-zero exit code.
- The YAML source remains authoritative; reports are derived artifacts.
