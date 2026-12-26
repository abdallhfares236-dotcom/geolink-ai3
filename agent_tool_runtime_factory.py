"""Explicit, least-privilege tool set for the governed chat runtime.

Only deterministic, side-effect-free numerical tools are exposed here. Network,
filesystem, database, image-generation and portable-skill handlers are deliberately
excluded until they receive individual reviewed contracts.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from math_engine import compute_slope_factor_of_safety, describe_numeric_series
from tool_audit_store import ToolAuditStore
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


def _plain_schema(value: Any) -> Any:
    """Normalize frozen mapping/tuple schemas before comparing exact contracts."""
    if isinstance(value, Mapping):
        return {key: _plain_schema(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain_schema(item) for item in value]
    return value


def register_governed_math_tools(registry: ToolRegistry) -> list[Any]:
    """Register approved pure-math handlers; safely reuse exact registrations."""
    if not isinstance(registry, ToolRegistry):
        raise TypeError("registry must be a ToolRegistry")
    definitions = (
        (
            ToolDefinition(
                name="describe_numeric_series",
                description="Summarize a numeric series with count, mean, standard deviation, minimum and maximum.",
                input_schema={
                    "type": "object",
                    "properties": {"values": {"type": "array"}},
                    "required": ["values"],
                    "additionalProperties": False,
                },
                permission="execute_safe",
                requires_approval=False,
                idempotent=True,
            ),
            describe_numeric_series,
        ),
        (
            ToolDefinition(
                name="compute_slope_factor_of_safety",
                description="Calculate an approximate factor of safety for a simple unreinforced slope model.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "height_m": {"type": "number"},
                        "slope_angle_deg": {"type": "number"},
                        "cohesion_kpa": {"type": "number"},
                        "friction_angle_deg": {"type": "number"},
                        "unit_weight_kn_m3": {"type": "number"},
                        "pore_pressure_ratio_ru": {"type": "number"},
                    },
                    "required": [
                        "height_m",
                        "slope_angle_deg",
                        "cohesion_kpa",
                        "friction_angle_deg",
                        "unit_weight_kn_m3",
                    ],
                    "additionalProperties": False,
                },
                permission="execute_safe",
                requires_approval=False,
                idempotent=True,
            ),
            compute_slope_factor_of_safety,
        ),
    )
    handlers = []
    for definition, handler in definitions:
        existing = registry.get(definition.name)
        if existing is not None:
            current = existing.definition
            same_contract = (
                current.name == definition.name
                and current.description == definition.description
                and _plain_schema(current.input_schema) == _plain_schema(definition.input_schema)
                and current.permission == definition.permission
                and current.requires_approval == definition.requires_approval
                and current.idempotent == definition.idempotent
            )
            if not same_contract or existing.handler is not handler:
                raise ValueError(
                    f"existing tool registration conflicts with governed math tool: {definition.name}"
                )
            # Streamlit may construct a fresh chat engine while reusing the
            # process-wide ApiIntegrationEngine registry. Exact re-registration
            # is therefore a no-op, never a duplicate registration.
        else:
            registry.register(definition, handler)
        handlers.append(handler)
    return handlers


def build_governed_math_runtime(
    *,
    approval_store: Any,
    audit_store_path: str = "workspace_data/tool_audit.sqlite3",
) -> tuple[ToolExecutionEngine, list[Any], ToolAuditStore]:
    """Build an audited live executor restricted to pure mathematical functions."""
    registry = ToolRegistry()
    tools = register_governed_math_tools(registry)
    audit_store = ToolAuditStore(audit_store_path)
    executor = ToolExecutionEngine(
        registry=registry,
        mode="live",
        audit_store=audit_store,
        approval_store=approval_store,
    )
    return executor, tools, audit_store
