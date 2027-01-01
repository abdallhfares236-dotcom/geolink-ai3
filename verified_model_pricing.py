"""Verified, expiring model price catalog; no prices are guessed or fetched implicitly."""
from __future__ import annotations
from datetime import datetime, timezone
import hashlib, json, math, re
from pathlib import Path
from typing import Any, Mapping, Sequence
from urllib.parse import urlparse
from agent_protocol import AgentMessage

_ID=re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_MODEL=re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_OFFICIAL_HOSTS={
    "openai":{"openai.com","platform.openai.com"},
    "anthropic":{"anthropic.com","docs.anthropic.com"},
    "groq":{"groq.com","console.groq.com"},
    "deepseek":{"deepseek.com","api-docs.deepseek.com"},
    "huggingface":{"huggingface.co","router.huggingface.co"},
}

class PricingCatalogError(ValueError):
    pass

def _parse_time(value:Any,name:str)->datetime:
    if not isinstance(value,str): raise PricingCatalogError(f"{name} must be an ISO-8601 timestamp")
    try: parsed=datetime.fromisoformat(value.replace("Z","+00:00"))
    except ValueError: raise PricingCatalogError(f"{name} is invalid") from None
    if parsed.tzinfo is None: raise PricingCatalogError(f"{name} must include a timezone")
    return parsed.astimezone(timezone.utc)

class VerifiedModelPricingCatalog:
    """Trusted deployment-owned prices in integer minor currency units per million tokens."""
    def __init__(self,path:str="data/model_pricing.json",*,now:datetime|None=None):
        self.path=Path(path)
        self.now=(now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        try:
            payload=json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError,json.JSONDecodeError):
            raise PricingCatalogError("verified model pricing catalog is unavailable") from None
        if not isinstance(payload,Mapping) or payload.get("schema_version")!=1:
            raise PricingCatalogError("pricing catalog schema version is unsupported")
        entries=payload.get("prices")
        if not isinstance(entries,list): raise PricingCatalogError("prices must be a list")
        self.entries={}
        seen=set()
        for item in entries:
            self._validate_entry(item)
            key=(item["provider"],item["model"])
            if key in seen or item["price_id"] in self.entries:
                raise PricingCatalogError("duplicate model price entry")
            seen.add(key)
            self.entries[item["price_id"]]=dict(item)

    @staticmethod
    def _validate_entry(item:Any)->None:
        required={"price_id","provider","model","currency","input_minor_per_million",
                  "output_minor_per_million","source_url","verified_at","expires_at","verified_by"}
        if not isinstance(item,Mapping) or set(item)!=required:
            raise PricingCatalogError("each price entry must contain the exact required fields")
        if not isinstance(item["price_id"],str) or not _ID.fullmatch(item["price_id"]):
            raise PricingCatalogError("price_id is invalid")
        provider=item["provider"]
        if provider not in _OFFICIAL_HOSTS:
            raise PricingCatalogError("provider has no approved official pricing source")
        if not isinstance(item["model"],str) or not _MODEL.fullmatch(item["model"]):
            raise PricingCatalogError("model identifier is invalid")
        if not isinstance(item["currency"],str) or not re.fullmatch(r"[A-Z]{3}",item["currency"]):
            raise PricingCatalogError("currency must be an uppercase three-letter code")
        for field in ("input_minor_per_million","output_minor_per_million"):
            value=item[field]
            if not isinstance(value,int) or isinstance(value,bool) or value<0 or value>9_000_000_000_000_000_000:
                raise PricingCatalogError(f"{field} must be a non-negative integer")
        if item["input_minor_per_million"]+item["output_minor_per_million"]<=0:
            raise PricingCatalogError("a paid model price must be non-zero")
        parsed=urlparse(str(item["source_url"]))
        allowed=_OFFICIAL_HOSTS[provider]
        if parsed.scheme!="https" or not parsed.hostname or not any(
            parsed.hostname==host or parsed.hostname.endswith("."+host) for host in allowed
        ):
            raise PricingCatalogError("pricing source must be an official HTTPS provider domain")
        verified=_parse_time(item["verified_at"],"verified_at")
        expires=_parse_time(item["expires_at"],"expires_at")
        if expires<=verified: raise PricingCatalogError("price expiry must follow verification time")
        if not isinstance(item["verified_by"],str) or not _ID.fullmatch(item["verified_by"]):
            raise PricingCatalogError("verified_by is invalid")

    def _active_entry(self,provider:str,model:str)->dict[str,Any]:
        matches=[x for x in self.entries.values() if x["provider"]==provider and x["model"]==model]
        if len(matches)!=1: raise PricingCatalogError("no unique verified price exists for this provider/model")
        item=matches[0]
        if _parse_time(item["verified_at"],"verified_at")>self.now:
            raise PricingCatalogError("model price verification is not yet effective")
        if _parse_time(item["expires_at"],"expires_at")<=self.now:
            raise PricingCatalogError("verified model price has expired")
        return item

    @staticmethod
    def _serialize_messages(messages:Sequence[Any])->bytes:
        if not isinstance(messages,(list,tuple)) or not messages or any(not isinstance(x,AgentMessage) for x in messages):
            raise PricingCatalogError("messages must contain AgentMessage entries")
        payload=[]
        for message in messages:
            payload.append({
                "role":message.role,"content":message.content,
                "tool_calls":[{"id":c.id,"name":c.name,"arguments":dict(c.arguments)} for c in message.tool_calls],
                "tool_call_id":message.tool_call_id,"name":message.name,"is_error":message.is_error,
            })
        try: encoded=json.dumps(payload,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode("utf-8")
        except (TypeError,ValueError): raise PricingCatalogError("messages are not finite JSON data") from None
        if len(encoded)>512*1024: raise PricingCatalogError("model input exceeds quote size limit")
        return encoded

    @staticmethod
    def _ceil_cost(tokens:int,rate:int)->int:
        return (tokens*rate+999_999)//1_000_000

    def quote(self,provider:str,model:str,messages:Sequence[Any],max_output_tokens:int)->dict[str,Any]:
        item=self._active_entry(provider,model)
        if isinstance(max_output_tokens,bool) or not isinstance(max_output_tokens,int) or not 1<=max_output_tokens<=32768:
            raise PricingCatalogError("max_output_tokens is invalid")
        encoded=self._serialize_messages(messages)
        # UTF-8 bytes are a conservative upper bound on tokenizer pieces; add
        # per-message framing overhead rather than risk under-reserving Arabic text.
        input_tokens_upper=len(encoded)+16*len(messages)
        amount=self._ceil_cost(input_tokens_upper,item["input_minor_per_million"])+self._ceil_cost(
            max_output_tokens,item["output_minor_per_million"])
        amount=max(1,amount)
        if amount > 9_000_000_000_000_000_000:
            raise PricingCatalogError("trusted quote exceeds the ledger integer limit")
        digest=hashlib.sha256(encoded+str(max_output_tokens).encode()).hexdigest()[:24]
        return {"amount_minor":amount,"currency":item["currency"],
                "quote_ref":f"{item['price_id']}.{digest}"}

    def settle(self,provider:str,model:str,usage:Mapping[str,int],reservation:Mapping[str,Any])->dict[str,Any]:
        if not isinstance(reservation,Mapping) or not isinstance(reservation.get("quote_ref"),str):
            raise PricingCatalogError("reservation quote reference is invalid")
        try: price_id,digest=reservation["quote_ref"].rsplit(".",1)
        except ValueError: raise PricingCatalogError("reservation quote reference is malformed") from None
        if not re.fullmatch(r"[a-f0-9]{24}",digest): raise PricingCatalogError("reservation quote digest is invalid")
        item=self.entries.get(price_id)
        if item is None or item["provider"]!=provider or item["model"]!=model:
            raise PricingCatalogError("reservation does not match a catalog price")
        if not isinstance(usage,Mapping): raise PricingCatalogError("usage must be a mapping")
        input_tokens,output_tokens=usage.get("input_tokens"),usage.get("output_tokens")
        valid=lambda x:isinstance(x,int) and not isinstance(x,bool) and x>=0
        if not valid(input_tokens) or not valid(output_tokens):
            # Missing usage is not free: settle the full reserved worst-case amount.
            actual=int(reservation["amount_minor"])
        else:
            actual=self._ceil_cost(input_tokens,item["input_minor_per_million"])+self._ceil_cost(
                output_tokens,item["output_minor_per_million"])
        ref="settle-"+hashlib.sha256(
            f"{reservation['reservation_id']}:{provider}:{model}:{actual}:{input_tokens}:{output_tokens}".encode()
        ).hexdigest()[:32]
        return {"actual_minor":actual,"settlement_ref":ref}
