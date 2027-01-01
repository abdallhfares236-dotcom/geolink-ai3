"""Provider-neutral agent tool-calling adapters with cost and transport gates."""
from __future__ import annotations
import json, re, time, urllib.error, urllib.request
from uuid import uuid4
from typing import Any, Callable, Mapping, Sequence
from agent_protocol import AgentMessage, AgentModelTurn, AgentToolCall, AgentToolSpec
from provider_registry import ProviderPolicyError, ProviderRegistry
from provider_approval import TrustedProviderApproval
from agent_inference_budget_guard import AgentInferenceBudgetGuard

class AgentProviderError(RuntimeError):
    def __init__(
        self, message: str, *, retryable: bool = False,
        response_received: bool = False, status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.retryable = bool(retryable)
        self.response_received = bool(response_received)
        self.status_code = status_code

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

class ProviderNeutralAgentGateway:
    """Provider adapters; every response requires usage recording and paid calls require reserve/settle/release."""
    PROVIDER_ENDPOINTS = {
        "openai": ("https://api.openai.com/v1/chat/completions","OPENAI_API_KEY","paid"),
        "groq": ("https://api.groq.com/openai/v1/chat/completions","GROQ_API_KEY","paid"),
        "deepseek": ("https://api.deepseek.com/chat/completions","DEEPSEEK_API_KEY","paid"),
        "openrouter": ("https://openrouter.ai/api/v1/chat/completions","OPENROUTER_API_KEY","free_only"),
        "huggingface": ("https://router.huggingface.co/v1/chat/completions","HF_TOKEN","paid"),
        "anthropic": ("https://api.anthropic.com/v1/messages","ANTHROPIC_API_KEY","paid"),
    }
    MODE_PROFILES = {
        "متكيف":{"instruction":"You are GeoLink AI. Be accurate and practical."},
        "تحليل أعمق":{"instruction":"Analyze carefully, verify assumptions, and report evidence."},
        "برمجة ومهام معقدة":{"instruction":"Solve engineering tasks carefully and validate edge cases."},
        "تخطيط ومهام طويلة":{"instruction":"Break long tasks into verifiable steps and track dependencies."},
    }
    MAX_OUTPUT_TOKENS=2048
    MAX_RESPONSE_BYTES=1_000_000

    def __init__(
        self,
        provider: str,
        model_name: str,
        *,
        approval: TrustedProviderApproval,
        run_id: str,
        usage_recorder: Callable[..., Any],
        budget_guard: AgentInferenceBudgetGuard | None = None,
        api_key: str | None = None,
        timeout: float = 25.0,
        transport: Callable[..., Mapping[str, Any]] | None = None,
        environ: Mapping[str, str] | None = None,
    ):
        if not isinstance(provider, str) or provider.strip().lower() not in self.PROVIDER_ENDPOINTS:
            raise AgentProviderError("provider is not supported")
        self.provider = provider.strip().lower()
        if not isinstance(model_name, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}", model_name
        ):
            raise AgentProviderError("model identifier is invalid")
        if not isinstance(approval, TrustedProviderApproval):
            raise AgentProviderError("trusted task-scoped provider approval is required")
        if not isinstance(run_id, str) or approval.task_id != run_id:
            raise AgentProviderError("provider approval does not match the agent run")
        if self.provider not in approval.allowed_providers or model_name not in approval.allowed_models:
            raise AgentProviderError("provider/model is not in the exact task approval")
        if not callable(usage_recorder):
            raise AgentProviderError("durable provider usage recorder is required")
        self.usage_recorder = usage_recorder
        self.model_name = model_name
        self.timeout = max(3.0, min(float(timeout), 60.0))
        self.transport = transport or self._send_json
        self.approval = approval
        self.run_id = run_id
        self.endpoint, key_name, self.billing_mode = self.PROVIDER_ENDPOINTS[self.provider]
        env = dict(environ or {})
        if api_key and api_key.strip():
            env[key_name] = api_key.strip()
        self.api_key = str(env.get(key_name, "")).strip()
        if self.provider == "huggingface" and not self.api_key:
            self.api_key = str(env.get("HUGGINGFACEHUB_API_TOKEN", "")).strip()
        if not self.api_key:
            raise AgentProviderError("provider credential is not configured")
        try:
            self.capability = ProviderRegistry(environ=env).select(
                self.provider,
                allowed_providers=approval.allowed_providers,
                allow_paid_calls=approval.allow_paid_calls,
                allow_free_calls=approval.allow_free_calls,
                model_name=self.model_name,
            )
        except ProviderPolicyError as exc:
            raise AgentProviderError(str(exc)) from None
        if self.capability.requires_budget:
            if not isinstance(budget_guard, AgentInferenceBudgetGuard):
                raise AgentProviderError(
                    "paid inference requires the trusted AgentInferenceBudgetGuard"
                )
            if budget_guard.approval != approval or budget_guard.run_id != run_id:
                raise AgentProviderError("budget guard approval/run does not match this gateway")
        elif budget_guard is not None:
            raise AgentProviderError("free-only provider must not receive a paid budget guard")
        self.budget_guard = budget_guard

    @staticmethod
    def _json_object(value:Any)->dict[str,Any]:
        if not isinstance(value,Mapping): raise AgentProviderError("tool arguments must be a JSON object")
        try:
            encoded=json.dumps(dict(value),ensure_ascii=False,allow_nan=False)
            if len(encoded.encode("utf-8"))>128*1024: raise AgentProviderError("tool arguments exceed size limit")
            return json.loads(encoded)
        except (TypeError,ValueError):
            raise AgentProviderError("tool arguments are not valid JSON") from None

    @staticmethod
    def _specs(tools:Sequence[AgentToolSpec]|None)->list[AgentToolSpec]:
        result=list(tools or ())
        if len(result)>64: raise AgentProviderError("too many tool declarations")
        seen=set()
        for item in result:
            if not isinstance(item,AgentToolSpec) or not re.fullmatch(r"[a-z][a-z0-9_.-]{1,63}",item.name):
                raise AgentProviderError("invalid tool declaration")
            if item.name in seen: raise AgentProviderError("duplicate tool declaration")
            seen.add(item.name)
            ProviderNeutralAgentGateway._json_object(item.input_schema)
        return result

    @staticmethod
    def _openai_messages(messages:Sequence[AgentMessage],system:str)->list[dict[str,Any]]:
        out=[{"role":"system","content":system}] if system else []
        for m in messages:
            if m.role=="user": out.append({"role":"user","content":m.content})
            elif m.role=="assistant":
                item={"role":"assistant","content":m.content or None}
                if m.tool_calls:
                    item["tool_calls"]=[{"id":c.id,"type":"function","function":{
                        "name":c.name,"arguments":json.dumps(dict(c.arguments),ensure_ascii=False,allow_nan=False)}} for c in m.tool_calls]
                out.append(item)
            elif m.role=="tool":
                if not m.tool_call_id: raise AgentProviderError("tool result is missing its call id")
                out.append({"role":"tool","tool_call_id":m.tool_call_id,"content":m.content})
        return out

    @staticmethod
    def _anthropic_messages(messages:Sequence[AgentMessage])->list[dict[str,Any]]:
        out=[]; pending=[]
        def flush():
            if pending: out.append({"role":"user","content":list(pending)}); pending.clear()
        for m in messages:
            if m.role=="tool":
                if not m.tool_call_id: raise AgentProviderError("tool result is missing its call id")
                pending.append({"type":"tool_result","tool_use_id":m.tool_call_id,"content":m.content,"is_error":bool(m.is_error)})
            else:
                flush()
                if m.role=="user": out.append({"role":"user","content":m.content})
                elif m.role=="assistant":
                    blocks=([{"type":"text","text":m.content}] if m.content else [])
                    blocks.extend({"type":"tool_use","id":c.id,"name":c.name,"input":dict(c.arguments)} for c in m.tool_calls)
                    if blocks: out.append({"role":"assistant","content":blocks})
        flush()
        return out

    @staticmethod
    def _send_json(*,url:str,headers:Mapping[str,str],body:Mapping[str,Any],timeout:float,max_bytes:int)->Mapping[str,Any]:
        req=urllib.request.Request(url=url,data=json.dumps(body,ensure_ascii=False,allow_nan=False).encode("utf-8"),
                                   headers=dict(headers),method="POST")
        response_received = False
        try:
            with urllib.request.build_opener(_NoRedirect()).open(req,timeout=timeout) as response:
                response_received = True
                raw=response.read(max_bytes+1)
            if len(raw)>max_bytes: raise AgentProviderError("provider response exceeded size limit", response_received=True)
            data=json.loads(raw.decode("utf-8")) if raw else {}
        except urllib.error.HTTPError as exc:
            retryable = exc.code in (408, 429, 500, 502, 503, 504)
            raise AgentProviderError(
                f"provider returned HTTP {exc.code}",
                retryable=retryable,
                response_received=True,
                status_code=exc.code,
            ) from None
        except (urllib.error.URLError, TimeoutError, OSError):
            raise AgentProviderError(
                "provider connection/read failed",
                retryable=True,
                response_received=response_received,
            ) from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise AgentProviderError("provider returned invalid JSON", response_received=True) from None
        if not isinstance(data,Mapping): raise AgentProviderError("provider response must be an object", response_received=True)
        return data

    def _record_usage(
        self, *, event_id: str, usage: Mapping[str, int], latency_ms: float
    ) -> None:
        result = self.usage_recorder(
            event_id=event_id,
            provider=self.provider,
            model=self.model_name,
            task_id=self.run_id,
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            total_tokens=usage.get("total_tokens"),
            latency_ms=max(0.0, float(latency_ms)),
            is_mock=False,
        )
        if result is False:
            raise RuntimeError("usage recorder rejected the event")

    def generate_agent_step(self,messages:Sequence[AgentMessage],tools:Sequence[AgentToolSpec]|None=None,
                            mode:str="متكيف")->AgentModelTurn:
        if not messages or any(not isinstance(x,AgentMessage) for x in messages):
            raise AgentProviderError("messages must contain AgentMessage entries")
        if any(x.role not in {"user", "assistant", "tool"} for x in messages):
            raise AgentProviderError("message role is invalid")
        specs=self._specs(tools)
        system=str(self.MODE_PROFILES.get(mode,self.MODE_PROFILES["متكيف"]).get("instruction",""))
        if self.provider=="anthropic":
            body={"model":self.model_name,"max_tokens":self.MAX_OUTPUT_TOKENS,
                  "messages":self._anthropic_messages(messages),"system":system}
            if specs: body["tools"]=[{"name":x.name,"description":x.description,"input_schema":dict(x.input_schema)} for x in specs]
            headers={"Content-Type":"application/json","x-api-key":self.api_key,"anthropic-version":"2026-10-21"}
        else:
            body={"model":self.model_name,"messages":self._openai_messages(messages,system),"max_tokens":self.MAX_OUTPUT_TOKENS}
            if specs: body["tools"]=[{"type":"function","function":{"name":x.name,"description":x.description,
                                                                    "parameters":dict(x.input_schema)}} for x in specs]
            headers={"Content-Type":"application/json","Authorization":f"Bearer {self.api_key}"}
        reservation=None
        if self.billing_mode=="paid":
            try: reservation=self.budget_guard.reserve(provider=self.provider,model=self.model_name,
                                                       messages=messages,max_output_tokens=self.MAX_OUTPUT_TOKENS)
            except Exception: raise AgentProviderError("budget reservation failed; inference blocked") from None
            if reservation is None or reservation is False: raise AgentProviderError("project budget insufficient")
        response_received = False
        usage_recorded = False
        usage = {}
        usage_event_id = "agent-usage-" + uuid4().hex
        request_started_at = time.monotonic()
        try:
            payload=self.transport(url=self.endpoint,headers=headers,body=body,timeout=self.timeout,max_bytes=self.MAX_RESPONSE_BYTES)
            response_received = True
            if not isinstance(payload,Mapping): raise AgentProviderError("provider response must be an object")
            if self.provider=="anthropic":
                blocks=payload.get("content") or []
                texts=[str(b.get("text") or "") for b in blocks if isinstance(b,Mapping) and b.get("type")=="text"]
                calls=[AgentToolCall(str(b.get("id") or ""),str(b.get("name") or ""),self._json_object(b.get("input") or {}))
                       for b in blocks if isinstance(b,Mapping) and b.get("type")=="tool_use"]
                usage_raw,finish=payload.get("usage") or {},payload.get("stop_reason")
            else:
                choices=payload.get("choices") or []
                if not choices or not isinstance(choices[0],Mapping): raise AgentProviderError("provider returned no assistant choice")
                msg=choices[0].get("message") or {}
                if not isinstance(msg,Mapping): raise AgentProviderError("invalid assistant message")
                content=msg.get("content")
                texts=[content] if isinstance(content,str) else [str(p.get("text") or "") for p in (content or [])
                    if isinstance(p,Mapping) and p.get("type")=="text"]
                calls=[]
                for c in msg.get("tool_calls") or []:
                    if not isinstance(c,Mapping): raise AgentProviderError("invalid tool call")
                    fn=c.get("function") or {}
                    if not isinstance(fn,Mapping): raise AgentProviderError("invalid function call")
                    try: args=json.loads(fn.get("arguments") or "{}")
                    except (TypeError,ValueError): raise AgentProviderError("malformed tool arguments") from None
                    calls.append(AgentToolCall(str(c.get("id") or ""),str(fn.get("name") or ""),self._json_object(args)))
                usage_raw,finish=payload.get("usage") or {},choices[0].get("finish_reason")
            if any(not c.id or not c.name for c in calls): raise AgentProviderError("tool call missing id or name")
            declared = {item.name for item in specs}
            if any(call.name not in declared for call in calls):
                raise AgentProviderError("provider proposed a tool that was not declared")
            usage={}
            if isinstance(usage_raw,Mapping):
                names=(("input_tokens","input_tokens" if self.provider=="anthropic" else "prompt_tokens"),
                       ("output_tokens","output_tokens" if self.provider=="anthropic" else "completion_tokens"),
                       ("total_tokens","total_tokens"))
                for target,key in names:
                    v=usage_raw.get(key)
                    if isinstance(v,int) and not isinstance(v,bool) and v>=0: usage[target]=v
                if "total_tokens" not in usage and "input_tokens" in usage and "output_tokens" in usage:
                    usage["total_tokens"]=usage["input_tokens"]+usage["output_tokens"]
            turn=AgentModelTurn(content="".join(texts).strip(),tool_calls=tuple(calls),
                                finish_reason=str(finish) if finish is not None else None,usage=usage)
            if self.billing_mode=="paid":
                try:
                    self.budget_guard.settle(reservation,usage=usage,provider=self.provider,model=self.model_name)
                except Exception:
                    # A provider response may already be billable. Keep the reservation
                    # open for reconciliation; never release it after dispatch.
                    raise AgentProviderError("usage settlement failed; budget reservation retained for reconciliation") from None
            try:
                self._record_usage(
                    event_id=usage_event_id,
                    usage=usage,
                    latency_ms=(time.monotonic()-request_started_at)*1000.0,
                )
            except Exception:
                raise AgentProviderError(
                    "provider usage persistence failed; response retained",
                    response_received=True,
                ) from None
            usage_recorded = True
            return turn
        except Exception as exc:
            # HTTP error responses may still be billable; retain their reservations.
            if getattr(exc, "response_received", False):
                response_received = True
            if response_received and not usage_recorded:
                try:
                    self._record_usage(
                        event_id=usage_event_id,
                        usage=usage,
                        latency_ms=(time.monotonic()-request_started_at)*1000.0,
                    )
                except Exception:
                    raise AgentProviderError(
                        "provider usage could not be persisted; response retained for reconciliation",
                        response_received=True,
                    ) from None
                usage_recorded = True
            # Release only when the transport failed before any provider response.
            if self.billing_mode=="paid" and reservation is not None and not response_received:
                try: self.budget_guard.release(reservation)
                except Exception: pass
            raise
