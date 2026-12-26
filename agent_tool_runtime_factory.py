"""Explicit, least-privilege tool set for the governed chat runtime.

Only deterministic, side-effect-free numerical tools are exposed here. Network,
filesystem, database, image-generation and portable-skill handlers are deliberately
excluded until they receive individual reviewed contracts.
"""
from __future__ import annotations

from typing import Any

from math_engine import compute_slope_factor_of_safety, describe_numeric_series
from tool_audit_store import ToolAuditStore
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry


def register_governed_math_tools(registry: ToolRegistry) -> list[Any]:
    """Register the approved pure-math contracts and handlers in a shared registry."""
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
