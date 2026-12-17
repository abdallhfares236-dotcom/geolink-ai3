# Institutional Architecture Decision Log
Record decisions affecting institutional boundaries, contracts, safety, data, or long-term dependencies.

## ADR-0001 — Institution is larger than GeoLink AI3
Status: Accepted. Treat GeoLink AI3 as an initial implementation foundation, not the complete institution. Preserve strategic portability.

## ADR-0002 — Logical layers before service decomposition
Status: Accepted. Maintain twelve logical layers; do not require twelve separate services. Avoid premature distributed-system complexity.

## ADR-0003 — Capability maturity requires evidence
Status: Accepted. Use planned, designed, implemented, tested, verified, and deprecated states with commit- and test-linked evidence.

## ADR-0004 — External models first, progressive independence
Status: Accepted. Use external/open models pragmatically while building evaluation, data, and specialist-model capabilities before considering large proprietary foundation-model training.

## ADR-0005 — Governed self-improvement only
Status: Accepted. All self-modification experiments require isolation, evaluation, review, authorization, and rollback.