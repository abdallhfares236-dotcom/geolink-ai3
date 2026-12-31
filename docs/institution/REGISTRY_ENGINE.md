# Institutional Architecture Registry Engine

## Purpose

`institutional_registry.py` is a read-only validator and reporter for the machine-readable institutional architecture records. It makes the architecture queryable and checks internal consistency before future automation consumes it.

`institutional_integration.py` validates the crosswalk between the eight sectors, twenty systems, twelve logical layers, and the implementation inventory. The integration contract is documented in [INTEGRATION_CONTRACT.md](INTEGRATION_CONTRACT.md).

## Run

```bash
python -m pip install -r requirements.txt
python institutional_registry.py
python institutional_registry.py --json
python institutional_integration.py --json
pytest -q tests/test_institutional_registry.py tests/test_institutional_integration.py
```

Use `--root PATH` to validate another checked-out repository directory.

## Registry validation performed

- Loads the sector, system, layer, dependency, maturity-state, and capability YAML documents.
- Checks integer registry versions, mapping/list shapes, unique identifiers, and unique positive sequence numbers.
- Checks that dependency edges and capability-to-system references point to known systems.
- Rejects duplicate dependency declarations, duplicate edges, and self-dependencies.
- Detects dependency cycles.
- Rejects unknown capability maturity states.
- Enforces evidence requirements before a capability may be marked `tested` or `verified`.
- Requires a separate operational assessment for `verified`.
- Reports system-to-capability record coverage in the machine-readable report.

## Integration validation performed

- Requires one known primary sector for each system.
- Requires one or more known logical layers for each system.
- Requires exactly one implementation-inventory record for each system.
- Validates `mapped` versus `gap` semantics and requires explanatory known gaps.
- Requires module and test references for mapped systems and verifies that each referenced file exists in the checkout.
- Rejects unsafe repository-relative paths, duplicate references within an entry, unknown systems, and missing inventory entries.
- Reports sector/system/layer coverage and mapped/gap inventory counts.

## Maturity policy

The initial `capabilities.yaml` records all twenty institutional systems as `designed`: this means the institutional blueprint defines their intended architecture. It does not claim that the corresponding runtime implementations exist or work.

The implementation inventory is a repository map, not a maturity promotion. The engine intentionally does not promote states automatically. Evidence must be reviewed and entered explicitly. A passing registry check means only that the records are structurally consistent; it is not proof of runtime correctness, security, or production readiness.

## Design constraints

- Read-only: no database, network, provider, Git, or runtime mutation.
- Deterministic JSON output suitable for CI and later dashboards.
- Standard validation errors return a non-zero exit code.
- The YAML source remains authoritative; reports are derived artifacts.
