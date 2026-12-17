# Institutional Runtime Traceability Inventory

## Purpose

`institution/architecture/implementation_map.yaml` links each of the twenty institutional systems to repository module and test paths, or explicitly records that no implementation is currently mapped.

The inventory is deliberately separate from capability maturity. It answers "where is relevant code and test material located?" It does not answer "does the capability work in production?"

## Validate

```bash
python institutional_traceability.py
python institutional_traceability.py --json
pytest -q tests/test_institutional_traceability.py
```

The validator checks:
- Every architecture system has exactly one inventory record.
- Every referenced module and test file exists inside the repository.
- Paths cannot escape the repository root.
- A mapped system has at least one module reference.
- A gap record cannot claim module or test references.
- Inventory status is limited to `mapped` or `gap`.

## Interpretation

A `mapped` record means that relevant repository files were identified for engineering review. It does not mean the files are complete, tested, secure, deployed, or production-ready.

A `gap` record explicitly means no module/test evidence is currently mapped for that system. Current gaps include multimodal runtime, robotics, and long-horizon AGI research.

The inventory never promotes a capability maturity state. Promotion to `tested` or `verified` remains governed by the evidence policy in [Registry Engine](REGISTRY_ENGINE.md).
