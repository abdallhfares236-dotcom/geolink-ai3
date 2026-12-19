import math

import pytest

from math_engine import evaluate_linear_expression


@pytest.mark.parametrize(
    ("expression", "variables", "expected"),
    [
        ("2 + 3 * 4", None, 14),
        ("sqrt(81) + x", {"x": 2}, 11.0),
        ("round(pi, 3)", None, 3.142),
        ("max(2, 7, 4) - min(1, 3)", None, 6),
        ("-3 ** 2", None, -9),
    ],
)
def test_safe_math_expression_supports_bounded_arithmetic(expression, variables, expected):
    result = evaluate_linear_expression(expression, variables)
    assert result["ok"] is True
    assert result["result"] == expected


@pytest.mark.parametrize(
    "expression",
    [
        "__import__('os').system('id')",
        "().__class__.__mro__",
        "(1).__class__",
        "[x for x in (1, 2, 3)]",
        "lambda: 1",
        "open('/etc/passwd')",
        "sqrt.__globals__",
        "2 ** 1000000",
    ],
)
def test_safe_math_expression_rejects_python_execution_and_escape_syntax(expression):
    result = evaluate_linear_expression(expression)
    assert result["ok"] is False
    assert "result" not in result


def test_safe_math_expression_rejects_invalid_variables_and_non_finite_values():
    assert evaluate_linear_expression("x + 1", {"x": True})["ok"] is False
    assert evaluate_linear_expression("x + 1", {"x": math.inf})["ok"] is False
    assert evaluate_linear_expression("pi + x", {"pi": 3, "x": 1})["ok"] is False
    assert evaluate_linear_expression("x + 1", {"not-valid": 2})["ok"] is False


def test_safe_math_expression_rejects_oversized_or_overly_complex_input():
    assert evaluate_linear_expression("1" * 1025)["ok"] is False
    assert evaluate_linear_expression("+".join(["1"] * 70))["ok"] is False

def test_safe_math_expression_rejects_excessive_parser_nesting():
    result = evaluate_linear_expression("(" * 200 + "1" + ")" * 200)
    assert result["ok"] is False
