# Signed skill evidence evaluation bridge

This adapter connects the paired skill-effectiveness evaluator to a trusted
benchmark-evidence loader.

## Trust boundary

The loader must independently verify the Ed25519 runner attestation, signing-key
identity, result digest, persisted row identity, and sandbox policy before it
returns an observation. The bridge checks the loader's explicit verification
marker and expected key ID, then checks benchmark ID/version, skill revision,
case identity, score, pass state, and evidence reference.

The bridge does **not** perform cryptographic verification and does not turn an
arbitrary callback into a trusted verifier. Production wiring must pass the
loader method of the reviewed PostgreSQL signed-evidence store configured with
a deployment-controlled public key. Tests use a fake loader solely to test the
contract.

No benchmark is executed by this adapter. No skill is changed or promoted,
worker permissions are untouched, and a human review remains mandatory.
