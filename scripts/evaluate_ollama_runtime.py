#!/usr/bin/env python3
"""Isolated Ollama local-inference runtime smoke test; Python standard library only."""
from __future__ import annotations
import argparse, hashlib, json, sys, time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

MODEL = "smollm2:135m-instruct-q4_K_M"
PROMPT = "Reply briefly with one sentence explaining what a local language model server does."

def request_json(base, path, body=None, timeout=600):
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
    req = Request(base.rstrip("/") + path, data=data, method="GET" if body is None else "POST",
                  headers={"Accept":"application/json","Content-Type":"application/json"})
    try:
        with urlopen(req, timeout=timeout) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise RuntimeError("ollama_response_too_large")
            parsed = json.loads(raw.decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        raise RuntimeError("ollama_request_failed:" + type(exc).__name__) from None
    if not isinstance(parsed, dict):
        raise RuntimeError("ollama_invalid_response_shape")
    return parsed

def wait_ready(base):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        try:
            result = request_json(base, "/api/version", timeout=3)
            if isinstance(result.get("version"), str):
                return result["version"]
        except RuntimeError:
            time.sleep(1)
    raise RuntimeError("ollama_readiness_timeout")

def model_record(base):
    tags = request_json(base, "/api/tags")
    models = tags.get("models")
    if not isinstance(models, list):
        raise RuntimeError("ollama_model_list_missing")
    for item in models:
        if isinstance(item, dict) and item.get("name") == MODEL:
            return item
    raise RuntimeError("ollama_model_missing_after_pull")

def pull_model(base):
    result = request_json(base, "/api/pull", {"name": MODEL, "stream": False}, timeout=900)
    if result.get("status") != "success":
        raise RuntimeError("ollama_model_pull_not_successful")
    return result

def inference(base):
    started = time.perf_counter()
    result = request_json(base, "/api/chat", {
        "model": MODEL,
        "messages": [{"role":"user","content":PROMPT}],
        "stream": False,
        "keep_alive": "2m",
        "options": {"temperature":0, "num_predict":96}
    }, timeout=300)
    elapsed_ms = round((time.perf_counter()-started)*1000, 3)
    message = result.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError("ollama_empty_model_response")
    if result.get("done") is not True:
        raise RuntimeError("ollama_generation_not_complete")
    return {
        "response_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "response_characters": len(content),
        "wall_time_ms": elapsed_ms,
        "prompt_tokens": result.get("prompt_eval_count"),
        "generated_tokens": result.get("eval_count"),
        "prompt_eval_ms": round(result.get("prompt_eval_duration",0)/1_000_000,3),
        "generation_ms": round(result.get("eval_duration",0)/1_000_000,3),
        "generation_tokens_per_second": round(
            result.get("eval_count",0)/(result.get("eval_duration",1)/1_000_000_000),3
        ) if result.get("eval_duration") else None,
        "completed": True
    }

def run(base, verify_only=False):
    version = wait_ready(base)
    pull_result = None
    if not verify_only:
        # The runtime starts with an empty volume; pull the pinned model before
        # querying /api/tags or attempting inference.
        pull_result = pull_model(base)
    record = model_record(base)
    first = inference(base)
    report = {
        "schema":"geolink.ollama-runtime-candidate-evaluation.v1",
        "candidate":"ollama/ollama:0.40.26",
        "model":MODEL,
        "model_license":"Apache-2.0 (Ollama library model card)",
        "activation_permitted":False,
        "status":"needs_human_review",
        "runtime_version":version,
        "model_digest":record.get("digest"),
        "model_size_bytes":record.get("size"),
        "model_pull_status":"success" if pull_result is not None else "verified_existing",
        "first_inference":first,
        "safety":{
            "isolated_ephemeral_ci_container":True,
            "production_data_used":False,
            "credentials_used":False,
            "external_model_api_calls":False,
            "candidate_installed_in_geolink_runtime":False
        },
        "limitations":[
            "This validates the Ollama serving path and one small model, not model intelligence or task quality.",
            "The model is 135M parameters and is not representative of production-grade reasoning.",
            "GitHub-hosted CI performance does not predict performance on the user's phone or a future persistent host.",
            "Model download requires outbound access to the official Ollama registry; no paid provider is used.",
            "Model weights and server binaries have separate licensing and provenance considerations."
        ]
    }
    if not verify_only:
        second = inference(base)
        report["second_inference"] = second
    return report

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--base-url",default="http://127.0.0.1:11434")
    parser.add_argument("--verify-only",action="store_true")
    parser.add_argument("--output")
    args=parser.parse_args()
    try:
        report=run(args.base_url,args.verify_only)
        rendered=json.dumps(report,indent=2,sort_keys=True)
        if args.output:
            with open(args.output,"w",encoding="utf-8") as handle:
                handle.write(rendered+"\n")
        print(rendered)
        return 0
    except (RuntimeError,OSError,ValueError) as exc:
        failure = {
            "schema":"geolink.ollama-runtime-candidate-evaluation.v1",
            "candidate":"ollama/ollama:0.40.26",
            "model":MODEL,
            "activation_permitted":False,
            "status":"failed",
            "error":str(exc),
        }
        rendered = json.dumps(failure, indent=2, sort_keys=True)
        if args.output:
            with open(args.output,"w",encoding="utf-8") as handle:
                handle.write(rendered+"\n")
        print(rendered,file=sys.stderr)
        return 1

if __name__=="__main__":
    raise SystemExit(main())
