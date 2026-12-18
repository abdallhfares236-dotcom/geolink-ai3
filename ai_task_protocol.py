"""Version-1 task and result contracts shared by GeoLink orchestration layers.

This module validates data only. It performs no network calls, model invocation,
queue writes, dynamic imports, or execution of task payloads.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import math
import re
from typing import Any, Mapping


_ALLOWED_PROVIDERS = {"gemini", "openai", "groq", "deepseek", "openrouter", "ollama", "mock", "local", "offline"}
_REQUEST_STATUSES = {"queued", "running", "completed", "failed", "blocked"}
_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,119}$")
_TASK_TYPE = re.compile(r"^[a-z][a-z0-9_.-]{1,99}$")
_CAPABILITY = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,79}$")
_MODEL_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$")
_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_.-]{0,79}$")
_SECRET_KEY_PARTS = (
    "apikey", "token", "password", "secret", "credential",
    "authorization", "privatekey", "clientsecret",
)
_MAX_METADATA_BYTES = 16 * 1024


def _check_identifier(value: Any, field_name: str, *, optional: bool = False) -> None:
    if value is None and optional:
        return
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError(f"{field_name} must be a valid identifier")


def _check_metadata(value: Any, depth: int = 0) -> None:
    if depth > 5:
        raise ValueError("metadata nesting exceeds 5 levels")
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str) or not key or len(key) > 80:
                raise ValueError("metadata keys must be non-empty strings of at most 80 characters")
            normalized = re.sub(r"[^a-z0-9]", "", key.lower())
            if any(part in normalized for part in _SECRET_KEY_PARTS):
                raise ValueError("metadata must not contain credential or secret fields")
            _check_metadata(item, depth + 1)
    elif isinstance(value, list):
        if len(value) > 100:
            raise ValueError("metadata arrays are limited to 100 items")
        for item in value:
            _check_metadata(item, depth + 1)
    elif isinstance(value, str):
        if len(value) > 4000:
            raise ValueError("metadata strings are limited to 4000 characters")
    elif value is None or isinstance(value, (bool, int)):
        return
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("metadata numbers must be finite")
    else:
        raise ValueError("metadata must contain JSON-compatible values")


def _metadata_copy(value: Any) -> dict[str, Any]:
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise ValueError("metadata must be a JSON object")
    _check_metadata(value)
    try:
        encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("metadata must contain JSON-compatible values") from exc
    if len(encoded.encode("utf-8")) > _MAX_METADATA_BYTES:
        raise ValueError("metadata exceeds 16 KiB")
    return json.loads(encoded)


@dataclass(frozen=True)
class TaskRequest:
    """Validated, provider-neutral description of one unit of work."""

    task_id: str
    task_type: str
    objective: str
    project_id: str | None = None
    requested_capabilities: tuple[str, ...] = field(default_factory=tuple)
    preferred_provider: str | None = None
    budget: float | None = None
    deadline: str | None = None
    idempotency_key: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    model_name: str | None = None

    def __post_init__(self) -> None:
        _check_identifier(self.task_id, "task_id")
        _check_identifier(self.project_id, "project_id", optional=True)
        if not isinstance(self.task_type, str) or not _TASK_TYPE.fullmatch(self.task_type):
            raise ValueError("task_type must be a valid lowercase task type")
        if not isinstance(self.objective, str) or not self.objective.strip() or len(self.objective) > 4000:
            raise ValueError("objective must be non-empty and at most 4000 characters")
        if not isinstance(self.requested_capabilities, (tuple, list)):
            raise ValueError("requested_capabilities must be a list or tuple")
        capabilities = tuple(self.requested_capabilities)
        if len(capabilities) > 30 or any(
            not isinstance(item, str) or not _CAPABILITY.fullmatch(item) for item in capabilities
        ):
            raise ValueError("requested_capabilities contains an invalid or excessive entry")
        if len(set(capabilities)) != len(capabilities):
            raise ValueError("requested_capabilities must not contain duplicates")
        object.__setattr__(self, "requested_capabilities", capabilities)
        if self.preferred_provider is not None and (
            not isinstance(self.preferred_provider, str)
            or self.preferred_provider.lower() not in _ALLOWED_PROVIDERS
        ):
            raise ValueError("preferred_provider is not supported")
        if self.budget is not None:
            if isinstance(self.budget, bool) or not isinstance(self.budget, (int, float)):
                raise ValueError("budget must be a finite non-negative number")
            if not math.isfinite(float(self.budget)) or not 0 <= float(self.budget) <= 1_000_000:
                raise ValueError("budget must be between 0 and 1000000")
            object.__setattr__(self, "budget", float(self.budget))
        if self.deadline is not None:
            if not isinstance(self.deadline, str) or len(self.deadline) > 64:
                raise ValueError("deadline must be an ISO-8601 timestamp")
            try:
                parsed = datetime.fromisoformat(self.deadline.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("deadline must be an ISO-8601 timestamp") from exc
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                raise ValueError("deadline must include a timezone")
        _check_identifier(self.idempotency_key, "idempotency_key", optional=True)
        if self.model_name is not None and (
            not isinstance(self.model_name, str) or not _MODEL_NAME.fullmatch(self.model_name)
        ):
            raise ValueError("model_name must be a valid explicit model identifier")
        object.__setattr__(self, "metadata", _metadata_copy(self.metadata))

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["requested_capabilities"] = list(self.requested_capabilities)
        return result


@dataclass(frozen=True)
class TaskResult:
    """Provider-neutral, secret-free outcome envelope for a task."""

    task_id: str
    status: str
    summary: str = ""
    artifacts: tuple[str, ...] = field(default_factory=tuple)
    provider: str | None = None
    is_mock: bool = True
    error_code: str | None = None

    def __post_init__(self) -> None:
        _check_identifier(self.task_id, "task_id")
        if not isinstance(self.status, str) or self.status not in _REQUEST_STATUSES:
            raise ValueError("status is not supported")
        if not isinstance(self.summary, str) or len(self.summary) > 4000:
            raise ValueError("summary must be a string of at most 4000 characters")
        if self.status == "completed" and not self.summary.strip():
            raise ValueError("completed results require a summary")
        if not isinstance(self.artifacts, (tuple, list)):
            raise ValueError("artifacts must be a list or tuple")
        artifacts = tuple(self.artifacts)
        if len(artifacts) > 50 or any(
            not isinstance(item, str) or not item.strip() or len(item) > 500 for item in artifacts
        ):
            raise ValueError("artifacts contains an invalid or excessive reference")
        object.__setattr__(self, "artifacts", artifacts)
        if self.provider is not None and (
            not isinstance(self.provider, str) or self.provider.lower() not in _ALLOWED_PROVIDERS
        ):
            raise ValueError("provider is not supported")
        if not isinstance(self.is_mock, bool):
            raise ValueError("is_mock must be a boolean")
        if self.error_code is not None and (
            not isinstance(self.error_code, str) or not _ERROR_CODE.fullmatch(self.error_code)
        ):
            raise ValueError("error_code must be a safe machine-readable code")
        if self.status == "failed" and not self.error_code:
            raise ValueError("failed results require an error_code")

    def to_dict(self) -> dict[str, Any]:
        result = asdict(self)
        result["artifacts"] = list(self.artifacts)
        return result


def validate_task_request(value: TaskRequest | Mapping[str, Any]) -> TaskRequest:
    """Return a validated TaskRequest from an instance or mapping."""
    if isinstance(value, TaskRequest):
        return value
    if not isinstance(value, Mapping):
        raise TypeError("task request must be a TaskRequest or mapping")
    return TaskRequest(**dict(value))


def validate_task_payload(value: Mapping[str, Any]) -> TaskRequest:
    """Validate a model-task envelope, including optional planner correlation metadata.

    The optional _geolink block is correlation-only metadata added by AgentTeamManager.
    It is never an approval, capability grant, or source of provider/budget authority.
    """
    if not isinstance(value, Mapping) or set(value) not in (
        {"task_request"}, {"task_request", "_geolink"}
    ):
        raise ValueError("task payload must contain task_request and optional _geolink metadata")
    if "_geolink" in value:
        metadata = value["_geolink"]
        required = {"team_id", "run_id", "step_id", "depends_on"}
        if not isinstance(metadata, Mapping) or set(metadata) != required:
            raise ValueError("planner correlation metadata has an invalid shape")
        _check_identifier(metadata["team_id"], "planner team_id")
        _check_identifier(metadata["run_id"], "planner run_id")
        _check_identifier(metadata["step_id"], "planner step_id")
        dependencies = metadata["depends_on"]
        if not isinstance(dependencies, (list, tuple)) or len(dependencies) > 200:
            raise ValueError("planner dependencies must be a list of at most 200 step ids")
        for dependency in dependencies:
            _check_identifier(dependency, "planner dependency")
        if len(set(dependencies)) != len(dependencies):
            raise ValueError("planner dependencies must not contain duplicates")
    return validate_task_request(value["task_request"])


def validate_task_result(value: TaskResult | Mapping[str, Any]) -> TaskResult:
    """Return a validated TaskResult from an instance or mapping."""
    if isinstance(value, TaskResult):
        return value
    if not isinstance(value, Mapping):
        raise TypeError("task result must be a TaskResult or mapping")
    return TaskResult(**dict(value))
