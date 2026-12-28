#!/usr/bin/env python3
"""Isolated Qdrant vector-store evaluation; standard library only."""
from __future__ import annotations
import argparse, json, math, random, sys, time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

COLLECTION = "geolink_qdrant_candidate_eval"
DOCUMENTS, DIMENSIONS, QUERY_COUNT, TOP_K = 1024, 64, 32, 5
SEED = 20261228

def normalize(v):
    norm = math.sqrt(sum(x*x for x in v))
    if not norm: raise ValueError("zero_vector")
    return [x/norm for x in v]

def dataset():
    rng = random.Random(SEED)
    vectors = [normalize([rng.gauss(0, 1) for _ in range(DIMENSIONS)]) for _ in range(DOCUMENTS)]
    tenants = [i % 4 for i in range(DOCUMENTS)]
    qrng = random.Random(SEED + 1)
    queries, qtenants = [], []
    for i in range(QUERY_COUNT):
        source = (i * 29) % DOCUMENTS
        queries.append(normalize([x + qrng.gauss(0, .015) for x in vectors[source]]))
        qtenants.append(tenants[source])
    return vectors, tenants, queries, qtenants

def exact_top_k(vectors, tenants, query, tenant, k=TOP_K):
    scores = [(sum(a*b for a,b in zip(query, v)), i) for i,v in enumerate(vectors) if tenants[i] == tenant]
    scores.sort(reverse=True)
    return [i for _,i in scores[:k]]

def recall_at_k(expected, actual):
    return 1.0 if not expected else len(set(expected).intersection(actual))/len(expected)

def percentile(values, fraction):
    if not values: raise ValueError("empty_measurements")
    ordered = sorted(values)
    return round(ordered[max(0, min(len(ordered)-1, math.ceil(fraction*len(ordered))-1))], 4)

def request_json(base, method, path, body=None):
    data = None if body is None else json.dumps(body, separators=(",", ":")).encode()
    req = Request(base.rstrip("/") + path, data=data, method=method,
                  headers={"Accept":"application/json","Content-Type":"application/json"})
    try:
        with urlopen(req, timeout=10) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000: raise RuntimeError("response_too_large")
            result = json.loads(raw.decode())
    except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
        raise RuntimeError("qdrant_request_failed:" + type(exc).__name__) from None
    if not isinstance(result, dict): raise RuntimeError("invalid_response_shape")
    return result

def wait_ready(base):
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        try: request_json(base, "GET", "/"); return
        except RuntimeError: time.sleep(1)
    raise RuntimeError("qdrant_readiness_timeout")

def benchmark(base):
    vectors, tenants, queries, qtenants = dataset()
    started = time.perf_counter()
    request_json(base, "PUT", "/collections/" + COLLECTION,
                 {"vectors":{"size":DIMENSIONS,"distance":"Cosine"}})
    points = [{"id":i,"vector":v,"payload":{"tenant":tenants[i],"source":"synthetic-v1"}}
              for i,v in enumerate(vectors)]
    for start in range(0, len(points), 256):
        request_json(base, "PUT", f"/collections/{COLLECTION}/points?wait=true",
                     {"points":points[start:start+256]})
    build_ms = round((time.perf_counter()-started)*1000, 3)
    recalls, qlat, exactlat = [], [], []
    for query, tenant in zip(queries, qtenants):
        t = time.perf_counter()
        expected = exact_top_k(vectors, tenants, query, tenant)
        exactlat.append((time.perf_counter()-t)*1000)
        t = time.perf_counter()
        response = request_json(base, "POST", f"/collections/{COLLECTION}/points/query",
            {"query":query,"limit":TOP_K,"with_payload":True,
             "filter":{"must":[{"key":"tenant","match":{"value":tenant}}]}})
        qlat.append((time.perf_counter()-t)*1000)
        rows = response.get("result",{}).get("points")
        if not isinstance(rows,list) or len(rows)!=TOP_K: raise RuntimeError("wrong_top_k")
        if any(not isinstance(x.get("payload"),dict) or x["payload"].get("tenant")!=tenant for x in rows):
            raise RuntimeError("tenant_filter_leak")
        recalls.append(recall_at_k(expected,[x.get("id") for x in rows]))
    info = request_json(base,"GET",f"/collections/{COLLECTION}")
    count = info.get("result",{}).get("points_count")
    if count != DOCUMENTS: raise RuntimeError("point_count_mismatch")
    return {
      "schema":"geolink.qdrant-candidate-evaluation.v1",
      "candidate":"qdrant/qdrant:v1.21.0","license":"Apache-2.0",
      "activation_permitted":False,"status":"needs_human_review",
      "dataset":{"id":"synthetic-random-unit-vectors-v1","documents":DOCUMENTS,
                 "dimensions":DIMENSIONS,"queries":QUERY_COUNT,"top_k":TOP_K,"tenant_partitions":4},
      "measurements":{"points_before_restart":count,"index_and_upsert_ms":build_ms,
        "recall_at_5_mean":round(sum(recalls)/len(recalls),6),
        "recall_at_5_min":round(min(recalls),6),
        "qdrant_query_p50_ms":percentile(qlat,.5),"qdrant_query_p95_ms":percentile(qlat,.95),
        "exact_python_query_p50_ms":percentile(exactlat,.5),
        "exact_python_query_p95_ms":percentile(exactlat,.95)},
      "safety":{"network_scope":"loopback-only local CI container","external_model_calls":False,
        "credentials_used":False,"production_data_used":False,"candidate_installed_in_geolink":False,
        "tenant_filter_checked":True},
      "limitations":["Synthetic vectors test storage mechanics, not embedding semantic quality.",
        "Exact Python cosine is a correctness baseline, not pgvector.",
        "Single-node ephemeral CI is not production capacity evidence.",
        "No candidate activation, deployment, or institutional runtime integration is authorized."]
    }

def verify_persistence(base):
    info=request_json(base,"GET",f"/collections/{COLLECTION}")
    count=info.get("result",{}).get("points_count")
    if count!=DOCUMENTS: raise RuntimeError("persistence_count_mismatch")
    _,_,queries,qtenants=dataset()
    response=request_json(base,"POST",f"/collections/{COLLECTION}/points/query",
        {"query":queries[0],"limit":TOP_K,"with_payload":True,
         "filter":{"must":[{"key":"tenant","match":{"value":qtenants[0]}}]}})
    rows=response.get("result",{}).get("points",[])
    if not isinstance(rows,list) or len(rows)!=TOP_K: raise RuntimeError("persistence_query_failed")
    return {"collection":COLLECTION,"points_after_restart":count,
            "query_after_restart":True,"persistence_verified":True}

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--base-url",default="http://127.0.0.1:6333")
    parser.add_argument("--mode",choices=("benchmark","verify-persistence"),default="benchmark")
    parser.add_argument("--output")
    args=parser.parse_args()
    try:
        wait_ready(args.base_url)
        report=benchmark(args.base_url) if args.mode=="benchmark" else verify_persistence(args.base_url)
        if args.mode=="benchmark" and report["measurements"]["recall_at_5_min"]<.95:
            raise RuntimeError("recall_threshold_failed")
        rendered=json.dumps(report,indent=2,sort_keys=True)
        if args.output:
            with open(args.output,"w",encoding="utf-8") as f: f.write(rendered+"\n")
        print(rendered); return 0
    except (RuntimeError,OSError,ValueError) as exc:
        print(json.dumps({"status":"failed","error":str(exc)}),file=sys.stderr); return 1

if __name__=="__main__": raise SystemExit(main())
