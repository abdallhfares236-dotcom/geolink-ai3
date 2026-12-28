# Ollama local-inference runtime candidate evaluation

## Candidate and license boundary

Ollama is a candidate local model runner, not an approved GeoLink dependency. The server source repository identifies an MIT license. The specific test model, `smollm2:135m-instruct-q4_K_M`, is listed in the Ollama model library with Apache-2.0 licensing and an approximately 105 MB quantized model. The server software license does not replace the separate model-weight license.

References:
- Ollama source and official Docker image: https://github.com/ollama/ollama
- Ollama release v0.40.26: https://github.com/ollama/ollama/releases/tag/v0.40.26
- Model card: https://ollama.com/library/smollm2:135m-instruct-q4_K_M

## Isolated practical test

The CI workflow runs `ollama/ollama:0.40.26` in an ephemeral container bound only to loopback, disables Ollama cloud features, and downloads the explicitly pinned 135M Q4 model from the official registry. It exercises the local version, model-list, model-pull, and chat APIs; captures wall time, token counts, generation throughput, model digest, and response hashes; then restarts the container with its named volume and verifies the model remains present and can generate again.

No API keys, paid provider, production data, GeoLink runtime install, or candidate activation are involved. Outbound network is needed only to obtain the public container/model artifacts.

## What this test can and cannot prove

A successful run proves that this version of Ollama can host and serve this small model in an ephemeral Linux CI environment and retain the downloaded model across a container restart. It does not measure task accuracy, advanced reasoning, phone compatibility, sustained uptime, thermal behavior, battery impact, or a persistent user's host capacity. The 135M model is a runtime smoke-test fixture, not a recommended institutional foundation model.

The user's currently available device is a phone, so this CI result must not be interpreted as proof that Ollama can run locally on that phone. A later device-specific feasibility test is required.

## Governance and disposition

- Candidate activation remains false.
- Keep the provider-neutral model gateway as the intended integration boundary.
- Do not install or deploy Ollama in the GeoLink production runtime from this test.
- Preserve run URL, artifact digest, model digest, measurements, failures, and decision in the institutional ledger once the approved ledger migration has been applied.
- If runtime succeeds, classify the result as a runner feasibility pass only; evaluate model quality and host fit separately before adoption.


## Failure analysis and reusable lesson (2026-12-28)

The first isolated CI attempt successfully started the pinned container and downloaded the runtime image, but failed with `ollama_model_missing_after_pull`. Log inspection showed the evaluator queried `/api/tags` before invoking its already-defined model-pull function. The workflow step was named as though it performed the pull, but the script had omitted that call. This was an orchestration-order defect, not evidence of an Ollama registry or runtime incompatibility.

Correction: a fresh run now calls the pinned `/api/pull` operation and checks its success response before listing the model and running inference. Restart verification deliberately skips the pull and proves the named volume retained the model. Failure reports are written to the configured JSON output path so failed attempts remain inspectable as artifacts.

Regression lesson: every integration smoke test must assert the complete lifecycle order (readiness → acquisition → inventory → execution → restart → persistence verification), not merely test constants and configuration. Candidate activation remains prohibited until the corrected workflow and all repository checks pass.


## Verified CI result — 2026-12-28

The corrected candidate run completed successfully:
- Workflow run: https://github.com/abdallhfares236-dotcom/geolink-ai3/actions/runs/52380722133
- Tested commit: `7670a8b7e958d21897b1e923290218486e61c6af`
- Merged PR: https://github.com/abdallhfares236-dotcom/geolink-ai3/pull/351
- Merge commit: `b3d6b07c16b03c5b4e34c38243b357171c470480`
- Artifact: `geolink-ollama-runtime-candidate-52380722133`, SHA-256 `f4cd223446ef7e96792dd0161bfed2b59ca97736b7baba58c8b1b2b0d469ed7b` (90-day retention).
- Runtime: Ollama `0.40.26`; model `smollm2:135m-instruct-q4_K_M`; model digest `fd316850965252d917ac2bf811adef10ba91e129e5f2809f2a24a8501ff73e4f`; model size 105,466,867 bytes.
- First local chat: 458.790 ms wall time, 25 generated tokens, 192.152 tokens/s.
- Second local chat: 137.911 ms wall time, 25 generated tokens, 194.039 tokens/s.
- Both responses had the same SHA-256, and the model remained present and usable after container restart.
- Safety evidence: ephemeral isolated CI container, no credentials, no paid external model API, no production data, and no installation into GeoLink runtime.
- All 15 PR check-runs passed, including Baseline CI, PostgreSQL integration, phone-to-cloud smoke, worker governance, skill lifecycle/effectiveness, and Ollama runtime evaluation.

Disposition remains `needs_human_review`; `activation_permitted=false`. This is a runtime feasibility pass only, not a quality benchmark or evidence of suitability for the user's phone or a persistent production host. The artifact is currently retained by GitHub Actions; the production institutional learning ledger remains unverified until the governed migration and readback are completed.
