"""Reviewed, bounded tools exposed to conversational agent turns."""
from __future__ import annotations

from typing import Any

from math_engine import (
    compute_slope_factor_of_safety,
    describe_numeric_series,
    evaluate_linear_expression,
)
from tool_audit_store import ToolAuditStore
from tool_runtime import ToolDefinition, ToolExecutionEngine, ToolRegistry
from tools import read_tabular_or_json_file


def build_agent_tool_runtime(
    audit_db_path: str = "workspace_data/geolink_tool_audit.sqlite3",
    *, audit_store: Any | None = None, approval_store: Any | None = None,
) -> tuple[ToolRegistry, ToolExecutionEngine, list[Any]]:
    """Build the allowlisted live runtime; unsafe connectors are intentionally omitted."""
    registry = ToolRegistry()
    definitions = [
        ToolDefinition(
            name="describe_numeric_series",
            description="Summarize a bounded list of numeric values.",
            input_schema={
                "type": "object",
                "properties": {
                    "values": {
                        "type": "array",
                        "items": {"type": "number"},
                        "minItems": 1,
                        "maxItems": 1000,
                    },
                },
                "required": ["values"],
                "additionalProperties": False,
            },
            permission="execute_safe",
            idempotent=True,
        ),
        ToolDefinition(
            name="compute_slope_factor_of_safety",
            description="Calculate an approximate slope factor of safety from bounded engineering inputs.",
            input_schema={
                "type": "object",
                "properties": {
                    "height_m": {"type": "number", "minimum": 0.01, "maximum": 100000},
                    "slope_angle_deg": {"type": "number", "minimum": 0.1, "maximum": 89.9},
                    "cohesion_kpa": {"type": "number", "minimum": 0, "maximum": 100000},
                    "friction_angle_deg": {"type": "number", "minimum": 0, "maximum": 89.9},
                    "unit_weight_kn_m3": {"type": "number", "minimum": 0.01, "maximum": 1000},
                    "pore_pressure_ratio_ru": {"type": "number", "minimum": 0, "maximum": 1},
                },
                "required": [
                    "height_m", "slope_angle_deg", "cohesion_kpa",
                    "friction_angle_deg", "unit_weight_kn_m3",
                ],
                "additionalProperties": False,
            },
            permission="execute_safe",
            idempotent=True,
        ),
        ToolDefinition(
            name="evaluate_linear_expression",
            description="Evaluate a bounded arithmetic expression without executing Python code.",
            input_schema={
                "type": "object",
                "properties": {
                    "expression": {"type": "string", "maxLength": 1024},
                    "variables": {
                        "type": "object",
                        "additionalProperties": {"type": "number"},
                    },
                },
                "required": ["expression"],
                "additionalProperties": False,
            },
            permission="execute_safe",
            idempotent=True,
        ),
        ToolDefinition(
            name="read_tabular_or_json_file",
            description="Read a bounded CSV, JSON, TXT, or image file inside an approved workspace root.",
            input_schema={
                "type": "object",
                "properties": {
                    "file_path": {"type": "string", "maxLength": 2048},
                    "max_rows": {"type": "integer", "minimum": 1, "maximum": 500},
                },
                "required": ["file_path"],
                "additionalProperties": False,
            },
            permission="read",
            idempotent=True,
        ),
    ]
    handlers = {
        "describe_numeric_series": describe_numeric_series,
        "compute_slope_factor_of_safety": compute_slope_factor_of_safety,
        "evaluate_linear_expression": evaluate_linear_expression,
        "read_tabular_or_json_file": read_tabular_or_json_file,
    }
    for definition in definitions:
        registry.register(definition, handler=handlers[definition.name])

    audit_store = audit_store if audit_store is not None else ToolAuditStore(audit_db_path)
    executor = ToolExecutionEngine(
        registry,
        mode="live",
        max_input_bytes=64 * 1024,
        max_runtime_sec=5.0,
        audit_store=audit_store,
        approval_store=approval_store,
    )
    tools = [handlers[definition.name] for definition in definitions]
    return registry, executor, tools
