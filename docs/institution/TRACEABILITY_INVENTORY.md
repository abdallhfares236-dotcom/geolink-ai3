# Institutional Runtime Traceability Inventory

## Purpose

The implementation map links each of the twenty architecture systems to existing repository modules and tests, or explicitly records a gap. It is a navigation and audit aid, not a capability certification.

## Validate

```bash
python institutional_traceability.py
python institutional_traceability.py --json
pytest -q tests/test_institutional_traceability.py
```

## Rules

- Every architecture system must have exactly one inventory record.
- Every referenced module and test must exist inside the repository root.
- Absolute paths and parent-directory traversal are rejected.
- A mapped record must reference at least one module.
- A gap record cannot claim module or test references.
- Inventory states are only `mapped` and `gap`.

A mapped record means only that relevant code/test files were located. It does not mean they are complete, correct, secure, deployed, or production-ready. The inventory never promotes capability maturity. PostgreSQL planning and worker modules are now present on main; sustained operation, fleet availability, and production SLOs remain separate evidence requirements.
