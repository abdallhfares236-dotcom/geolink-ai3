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
    """يقيّم تعبيراً حسابياً بسيطاً آمناً باستخدام دوال math الأساسية فقط."""
    if not expression or not isinstance(expression, str):
        return {"ok": False, "error": "التعبير expression مطلوب."}

    allowed_names: Dict[str, Any] = {
        k: getattr(math, k)
        for k in (
            "sqrt", "sin", "cos", "tan", "asin", "acos", "atan",
            "radians", "degrees", "log", "log10", "exp", "abs", "pi", "e",
        )
        if hasattr(math, k)
    }
    allowed_names["round"] = round
    allowed_names["min"] = min
    allowed_names["max"] = max

    if isinstance(variables, dict):
        for var_name, var_val in variables.items():
            if isinstance(var_name, str) and var_name.isidentifier() and var_name not in allowed_names:
                allowed_names[var_name] = float(var_val)

    try:
        value = eval(expression, {"__builtins__": {}}, allowed_names)
        return {"ok": True, "expression": expression, "result": value}
    except Exception as exc:
        return {"ok": False, "error": f"تعذر تقييم التعبير: {exc}"}


MATH_TOOLS = [
    describe_numeric_series,
    compute_slope_factor_of_safety,
    evaluate_linear_expression,
]
