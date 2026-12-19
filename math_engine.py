import ast
import math
from typing import Any, Dict, List


def describe_numeric_series(values: List[float]) -> Dict[str, Any]:
    """يحسب ملخصاً إحصائياً أساسياً لقائمة أرقام (العدد، المتوسط، الانحراف المعياري، الأدنى، الأقصى)."""
    if not isinstance(values, list):
        return {"ok": False, "error": "المدخل values يجب أن يكون قائمة أرقام."}

    nums = [
        float(x) for x in values
        if isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(float(x))
    ]
    if not nums:
        return {"ok": False, "error": "لا توجد أرقام صالحة في القائمة."}

    n = len(nums)
    mean_val = sum(nums) / n
    variance = sum((x - mean_val) ** 2 for x in nums) / n
    std_dev = math.sqrt(variance)

    return {
        "ok": True,
        "count": n,
        "min": round(min(nums), 6),
        "max": round(max(nums), 6),
        "mean": round(mean_val, 6),
        "std_dev": round(std_dev, 6),
    }


def compute_slope_factor_of_safety(
    height_m: float,
    slope_angle_deg: float,
    cohesion_kpa: float,
    friction_angle_deg: float,
    unit_weight_kn_m3: float,
    pore_pressure_ratio_ru: float = 0.0,
) -> Dict[str, Any]:
    """يحسب معامل أمان تقريبي لمنحدر غير مسلح بطريقة الشريحة المبسطة."""
    try:
        h = float(height_m)
        beta_deg = float(slope_angle_deg)
        c = float(cohesion_kpa)
        phi_deg = float(friction_angle_deg)
        gamma = float(unit_weight_kn_m3)
        ru = float(pore_pressure_ratio_ru)
    except (TypeError, ValueError) as exc:
        return {"ok": False, "error": f"مدخلات عددية غير صالحة: {exc}"}

    if h <= 0 or gamma <= 0 or not (0 < beta_deg < 90):
        return {
            "ok": False,
            "error": "يجب أن تكون الارتفاع والوزن النوعي أكبر من صفر، وزاوية المنحدر بين 0 و90 درجة.",
        }

    beta_rad = math.radians(beta_deg)
    phi_rad = math.radians(phi_deg)
    sin_beta = math.sin(beta_rad)
    cos_beta = math.cos(beta_rad)
    tan_phi = math.tan(phi_rad)

    if sin_beta == 0 or cos_beta == 0:
        return {"ok": False, "error": "زاوية المنحدر تؤدي إلى قسمة على صفر."}

    driving = gamma * h * sin_beta * cos_beta
    if driving == 0:
        return {"ok": False, "error": "القوة الدافعة تساوي صفراً."}

    resisting = c + gamma * h * (cos_beta ** 2 - ru) * tan_phi
    fos = resisting / driving

    if fos < 1.0:
        stability = "غير مستقر (خطر انهيار)"
    elif fos < 1.25:
        stability = "حرج / يحتاج متابعة أو تدعيم"
    else:
        stability = "مستقر ضمن الحدود التقريبية"

    return {
        "ok": True,
        "factor_of_safety": round(fos, 4),
        "stability_status": stability,
        "resisting_term": round(resisting, 4),
        "driving_term": round(driving, 4),
    }


def evaluate_linear_expression(expression: str, variables: Dict[str, float] | None = None) -> Dict[str, Any]:
    """Evaluate a bounded arithmetic AST; never execute Python source with eval/exec."""
    if not isinstance(expression, str) or not expression.strip():
        return {"ok": False, "error": "التعبير expression مطلوب."}
    if len(expression) > 1024:
        return {"ok": False, "error": "التعبير يتجاوز الحد الأقصى المسموح."}
    if variables is not None and not isinstance(variables, dict):
        return {"ok": False, "error": "variables يجب أن تكون كائناً رقمياً."}

    functions = {
        "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
        "asin": math.asin, "acos": math.acos, "atan": math.atan,
        "radians": math.radians, "degrees": math.degrees,
        "log": math.log, "log10": math.log10, "exp": math.exp,
        "abs": abs, "round": round, "min": min, "max": max,
    }
    values: Dict[str, Any] = {"pi": math.pi, "e": math.e}
    for name, value in (variables or {}).items():
        if (not isinstance(name, str) or not name.isidentifier()
                or name in functions or name in values):
            return {"ok": False, "error": "اسم متغير غير صالح أو محجوز."}
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return {"ok": False, "error": "يجب أن تكون قيم المتغيرات أرقاماً."}
        if isinstance(value, float) and not math.isfinite(value):
            return {"ok": False, "error": "يجب أن تكون قيم المتغيرات أرقاماً منتهية."}
        values[name] = value

    binary_ops = {
        ast.Add: lambda a, b: a + b,
        ast.Sub: lambda a, b: a - b,
        ast.Mult: lambda a, b: a * b,
        ast.Div: lambda a, b: a / b,
        ast.FloorDiv: lambda a, b: a // b,
        ast.Mod: lambda a, b: a % b,
        ast.Pow: lambda a, b: a ** b,
    }
    unary_ops = {ast.UAdd: lambda a: +a, ast.USub: lambda a: -a}

    def checked_number(value: Any) -> int | float:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("only numeric values are allowed")
        if isinstance(value, int) and value.bit_length() > 4096:
            raise ValueError("integer result exceeds the safety limit")
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError("numeric result is not finite")
        return value

    try:
        parsed = ast.parse(expression, mode="eval")
        nodes = list(ast.walk(parsed))
        if len(nodes) > 128:
            raise ValueError("expression is too complex")

        def evaluate(node: ast.AST, depth: int = 0) -> int | float:
            if depth > 24:
                raise ValueError("expression nesting exceeds the safety limit")
            if isinstance(node, ast.Expression):
                return evaluate(node.body, depth + 1)
            if isinstance(node, ast.Constant):
                return checked_number(node.value)
            if isinstance(node, ast.Name):
                if node.id not in values:
                    raise ValueError("unknown variable or constant")
                return checked_number(values[node.id])
            if isinstance(node, ast.UnaryOp) and type(node.op) in unary_ops:
                return checked_number(unary_ops[type(node.op)](evaluate(node.operand, depth + 1)))
            if isinstance(node, ast.BinOp) and type(node.op) in binary_ops:
                left = evaluate(node.left, depth + 1)
                right = evaluate(node.right, depth + 1)
                if isinstance(node.op, ast.Pow) and abs(float(right)) > 100:
                    raise ValueError("power exponent exceeds the safety limit")
                return checked_number(binary_ops[type(node.op)](left, right))
            if isinstance(node, ast.Call):
                if not isinstance(node.func, ast.Name) or node.func.id not in functions:
                    raise ValueError("function is not allowed")
                if node.keywords or not node.args or len(node.args) > 10:
                    raise ValueError("function arguments are not allowed")
                args = [evaluate(arg, depth + 1) for arg in node.args]
                return checked_number(functions[node.func.id](*args))
            raise ValueError("expression contains a forbidden syntax element")

        result = evaluate(parsed)
        return {"ok": True, "expression": expression, "result": result}
    except (SyntaxError, ArithmeticError, TypeError, ValueError, OverflowError, RecursionError):
        return {"ok": False, "error": "تعذر تقييم التعبير: صياغة أو عملية رقمية غير مسموحة."}


MATH_TOOLS = [
    describe_numeric_series,
    compute_slope_factor_of_safety,
    evaluate_linear_expression,
]
