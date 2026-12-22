"""Model intelligence lab: architecture literacy, capability experiments, and safe reproduction.

This module stores reviewed, source-backed knowledge about public model families.
It does not infer private model internals, download weights, train models, or make
provider calls. Reproduction means independently implementing or adapting a
capability using licensed artifacts and measurable acceptance tests.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any


@dataclass(frozen=True)
class ModelFamily:
    family_id: str
    name: str
    mechanism: str
    strengths: tuple[str, ...]
    limitations: tuple[str, ...]
    capability_paths: tuple[str, ...]
    evaluation_tasks: tuple[str, ...]


MODEL_FAMILIES = (
    ModelFamily("decoder_transformer", "Autoregressive decoder Transformer",
        "Causal self-attention predicts the next token; scaling, data quality, context, and post-training shape behavior.",
        ("generation", "in-context learning", "tool-use post-training", "code and reasoning patterns"),
        ("quadratic attention cost without efficient variants", "hallucination and prompt sensitivity", "knowledge staleness"),
        ("licensed pretrained checkpoint", "instruction tuning or adapters", "retrieval and tool augmentation", "distillation from permitted teacher outputs"),
        ("held-out reasoning", "code execution tests", "tool-call exactness", "long-context retrieval")),
    ModelFamily("encoder_only", "Encoder-only bidirectional Transformer",
        "Bidirectional self-attention builds contextual representations without an autoregressive decoder.",
        ("classification", "token labeling", "semantic representation", "reranking backbones"),
        ("not natively generative", "task adaptation can be data hungry"),
        ("licensed encoder checkpoint", "contrastive representation tuning", "task-specific heads"),
        ("classification F1", "retrieval Recall@k", "calibration")),
    ModelFamily("retrieval_augmented", "Retrieval-augmented generation systems",
        "A retriever selects external evidence that is injected into a generator's context with provenance.",
        ("fresh knowledge", "source-grounded answers", "domain-specific knowledge without full retraining"),
        ("retrieval misses", "source conflicts", "prompt injection", "citation faithfulness"),
        ("hybrid lexical-vector retrieval", "reranking", "citation verification", "graph retrieval"),
        ("Recall@k", "answer faithfulness", "citation precision", "freshness")),
    ModelFamily("encoder_decoder", "Encoder-decoder Transformer",
        "An encoder builds bidirectional input representations and a decoder generates conditioned outputs.",
        ("translation", "summarization", "structured text transformation"),
        ("task and domain dependence", "generation latency"),
        ("licensed checkpoint adaptation", "task-specific supervised fine-tuning", "retrieval augmentation"),
        ("translation adequacy", "summary factuality", "sequence exactness")),
    ModelFamily("mixture_of_experts", "Sparse Mixture of Experts",
        "A router activates a subset of expert networks for each token or input.",
        ("conditional capacity", "specialization", "compute-efficient scaling at inference"),
        ("routing instability", "load imbalance", "distributed serving complexity"),
        ("open MoE checkpoint", "small expert-router prototype", "routing ablation"),
        ("expert load balance", "quality per active FLOP", "routing robustness")),
    ModelFamily("diffusion", "Diffusion and flow-matching models",
        "A learned denoising or vector field process transforms noise toward a data sample.",
        ("image generation", "audio and video synthesis", "iterative refinement"),
        ("sampling cost", "conditioning fidelity", "safety and provenance concerns"),
        ("licensed latent diffusion checkpoint", "small conditional denoiser", "distilled sampler"),
        ("prompt adherence", "perceptual quality", "sampling steps versus quality")),
    ModelFamily("vision_language", "Vision-language models",
        "Visual encoders or patch tokens are aligned with a language model for joint perception and generation.",
        ("image understanding", "visual question answering", "document and scene analysis"),
        ("spatial precision", "OCR errors", "visual hallucinations"),
        ("licensed VLM checkpoint", "vision encoder plus language adapter", "grounded visual retrieval"),
        ("VQA accuracy", "OCR exact match", "grounding and localization")),
    ModelFamily("speech_audio", "Speech and audio models",
        "Audio encoders, acoustic tokenizers, transducers, or codec language models map between waveforms and text/audio tokens.",
        ("speech recognition", "speech synthesis", "speaker and acoustic event tasks"),
        ("noise and accent robustness", "latency", "speaker privacy"),
        ("licensed ASR/TTS models", "task adapters", "streaming chunk evaluation"),
        ("word error rate", "latency", "speaker leakage tests")),
    ModelFamily("embedding_reranker", "Embedding and reranking models",
        "Encoders map text or multimodal inputs into vector spaces; cross-encoders score candidate relevance.",
        ("semantic retrieval", "deduplication", "ranking and classification"),
        ("domain drift", "embedding anisotropy", "retrieval bias"),
        ("licensed embedding checkpoint", "contrastive fine-tuning", "hybrid lexical-vector retrieval"),
        ("Recall@k", "MRR", "nDCG", "calibration")),
    ModelFamily("state_space", "State-space sequence models",
        "Structured state transitions process sequences with approximately linear scaling in sequence length.",
        ("long-sequence efficiency", "streaming inference", "memory-efficient sequence modeling"),
        ("hardware and kernel sensitivity", "ecosystem maturity", "task-dependent quality"),
        ("open checkpoint", "small state-space layer prototype", "hybrid attention-state architecture"),
        ("long-context recall", "throughput", "memory per token")),
    ModelFamily("world_model", "World models and predictive latent dynamics",
        "A learned latent state predicts future observations or outcomes under actions.",
        ("planning", "simulation", "model-based control"),
        ("distribution shift", "compounding prediction error", "evaluation difficulty"),
        ("small domain simulator", "latent dynamics model", "offline model-based planning"),
        ("multi-step prediction error", "planning success", "uncertainty calibration")),
    ModelFamily("agent_system", "Tool-using and multi-agent systems",
        "A model or policy selects tools, observes results, maintains state, and delegates work under orchestration.",
        ("workflow automation", "tool execution", "parallel specialization"),
        ("prompt injection", "tool misuse", "coordination overhead", "non-deterministic completion"),
        ("typed tool contracts", "sandboxed execution", "durable state machine", "critic and verifier agents"),
        ("tool-call validity", "task completion", "recovery rate", "policy violation rate")),
)

_FAMILY_INDEX = {item.family_id: item for item in MODEL_FAMILIES}


def list_model_families() -> list[dict[str, Any]]:
    """Return a serializable, immutable-by-convention public architecture map."""
    return [{
        "family_id": item.family_id, "name": item.name, "mechanism": item.mechanism,
        "strengths": list(item.strengths), "limitations": list(item.limitations),
        "capability_paths": list(item.capability_paths),
        "evaluation_tasks": list(item.evaluation_tasks),
    } for item in MODEL_FAMILIES]


def get_model_family(family_id: str) -> ModelFamily | None:
    return _FAMILY_INDEX.get(family_id) if isinstance(family_id, str) else None


def validate_model_study(study: dict[str, Any]) -> dict[str, Any]:
    """Validate a source-backed study proposal without asserting its claims are true."""
    if not isinstance(study, dict):
        raise TypeError("study must be an object")
    required = ("model_name", "family_id", "source_urls", "license_status",
                "capabilities_claimed", "benchmark_protocol", "limitations")
    missing = [key for key in required if key not in study]
    if missing:
        raise ValueError("study missing fields: " + ", ".join(missing))
    if study["family_id"] not in _FAMILY_INDEX:
        raise ValueError("unknown model family")
    urls = study["source_urls"]
    if not isinstance(urls, list) or not urls or len(urls) > 20:
        raise ValueError("source_urls must contain 1-20 primary evidence URLs")
    for url in urls:
        if not isinstance(url, str) or not re.fullmatch(r"https://[^\s]+", url):
            raise ValueError("model study sources must be HTTPS URLs")
    if study["license_status"] not in {"open_permissive", "open_restrictive", "commercial_licensed", "commercial", "research_only", "unknown"}:
        raise ValueError("invalid license_status")
    for field in ("capabilities_claimed", "limitations"):
        if not isinstance(study[field], list) or not study[field] or any(
            not isinstance(value, str) or not value.strip() for value in study[field]
        ):
            raise ValueError(field + " must be a non-empty list of strings")
    protocol = study["benchmark_protocol"]
    if not isinstance(protocol, dict) or not protocol.get("dataset") or not protocol.get("metrics"):
        raise ValueError("benchmark_protocol requires dataset and metrics")
    return {
        "model_name": str(study["model_name"])[:160],
        "family_id": study["family_id"],
        "source_urls": list(dict.fromkeys(urls)),
        "license_status": study["license_status"],
        "capabilities_claimed": [str(x)[:240] for x in study["capabilities_claimed"]],
        "benchmark_protocol": protocol,
        "limitations": [str(x)[:240] for x in study["limitations"]],
        "claims_verified": False,
        # A license label is only a submitted claim; it is not proof of artifact
        # identity, license scope, data rights, or permission to reproduce.
        "reproduction_authorized": False,
        "requires_human_review": True,
    }


def evaluate_reproduction_plan(plan: dict[str, Any]) -> dict[str, Any]:
    """Gate capability reproduction on rights, evaluation, budget, and safety evidence."""
    if not isinstance(plan, dict):
        raise TypeError("plan must be an object")
    required = ("artifact_license_verified", "data_rights_verified", "security_reviewed",
                "benchmark_defined", "baseline_recorded", "budget_approved",
                "reproduction_method")
    if any(key not in plan for key in required):
        raise ValueError("reproduction plan is missing gate fields")
    for key in required[:-1]:
        if not isinstance(plan[key], bool):
            raise ValueError(key + " must be boolean")
    if not isinstance(plan["reproduction_method"], str) or not plan["reproduction_method"].strip():
        raise ValueError("reproduction_method is required")
    blockers = [key for key in required[:-1] if not plan[key]]
    if plan["reproduction_method"] in {"extract_private_weights", "steal_checkpoint", "bypass_access_controls"}:
        blockers.append("prohibited_method")
    allowed = not blockers
    return {
        "decision": "eligible_for_review" if allowed else "blocked",
        "blockers": blockers,
        # This evaluator is a pre-review evidence check, never an execution grant.
        # Downloading, training, and deployment require a separate trusted approval
        # workflow that verifies the artifact, license scope, and approved budget.
        "execution_authorized": False,
        "can_download_weights": False,
        "can_train": False,
        "can_deploy": False,
        "requires_human_review": True,
    }


def compare_capability_results(
    baseline: dict[str, float], candidate: dict[str, float],
) -> dict[str, Any]:
    """Compare metrics with explicit direction; caller must supply comparable measurements."""
    if not isinstance(baseline, dict) or not isinstance(candidate, dict) or set(baseline) != set(candidate):
        raise ValueError("baseline and candidate must contain identical metric keys")
    metrics = {}
    for name in baseline:
        left, right = baseline[name], candidate[name]
        if isinstance(left, bool) or isinstance(right, bool) or not isinstance(left, (int, float)) or not isinstance(right, (int, float)):
            raise ValueError("metric values must be numeric")
        metrics[name] = {"baseline": float(left), "candidate": float(right),
                         "absolute_delta": float(right - left)}
    return {"metrics": metrics, "automatic_winner": None,
            "note": "Metric direction, confidence intervals, data leakage, and cost must be reviewed before selecting a winner."}
