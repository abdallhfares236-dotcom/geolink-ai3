import ast
import importlib.util
import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

AGENT_ROLES: tuple[str, ...] = (
    "general",
    "coder",
    "researcher",
    "ui_builder",
    "tester",
)

FORBIDDEN_MODULES = {
    "os",
    "sys",
    "subprocess",
    "shutil",
    "socket",
    "requests",
    "urllib",
    "http",
    "ftplib",
    "smtplib",
    "sqlite3",
    "pickle",
    "ctypes",
    "importlib",
    "pathlib",
    "glob",
    "tempfile",
    "builtins",
}

FORBIDDEN_CALLS = {
    "eval",
    "exec",
    "compile",
    "__import__",
    "open",
    "input",
    "breakpoint",
    "getattr",
    "setattr",
    "delattr",
    "vars",
    "locals",
    "globals",
}


class SkillRegistry:
    """
    سجل مركزي لإدارة المهارات المكيّفة وفحصها أمنياً وربطها بالأدوار المتخصصة.
    """

    def __init__(
        self,
        skills_dir: str = "custom_skills",
        registry_file: str = "workspace_data/skills_registry.json",
    ):
        self.skills_dir = Path(skills_dir)
        self.registry_file = Path(registry_file)
        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)
        if not self.registry_file.exists():
            self._save_registry([])

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _load_registry(self) -> List[Dict[str, Any]]:
        try:
            raw = json.loads(self.registry_file.read_text(encoding="utf-8"))
            return raw if isinstance(raw, list) else []
        except Exception:
            return []

    def _save_registry(self, items: List[Dict[str, Any]]) -> None:
        self.registry_file.write_text(
            json.dumps(items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    @staticmethod
    def _sanitize_name(name: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9_]+", "_", (name or "").strip()).strip("_").lower()
        return cleaned or "custom_skill"

    @staticmethod
    def _normalize_roles(roles: Optional[List[str]]) -> List[str]:
        if not roles:
            return ["general"]
        normalized: List[str] = []
        for r in roles:
            clean = str(r).strip().lower()
            if clean in AGENT_ROLES and clean not in normalized:
                normalized.append(clean)
        return normalized or ["general"]

    @staticmethod
    def evaluate_source(source: str, license_name: str = "MIT") -> Dict[str, Any]:
        """يقيّم مصدر المهارة ورخصتها بشكل مبسط وقابل للتتبع."""
        src_clean = (source or "internal_adapted").strip().lower()
        lic_clean = (license_name or "MIT").strip().upper()

        score = 50
        if any(k in src_clean for k in ("official", "internal", "geolink", "verified")):
            score += 30
        elif any(k in src_clean for k in ("replica", "adapted", "open", "github")):
            score += 20

        if lic_clean in ("MIT", "APACHE-2.0", "APACHE 2.0", "BSD-3-CLAUSE", "BSD"):
            score += 15

        score = max(0, min(score, 100))
        return {
            "source": source or "internal_adapted",
            "license": license_name or "MIT",
            "trust_score": score,
            "reviewed_at": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    def scan_code(python_code: str, expected_func_name: str) -> Dict[str, Any]:
        """يفحص صحة الصياغة عبر AST ويتأكد من وجود الدالة وخلو الكود من العناصر المحظورة."""
        if not python_code or not isinstance(python_code, str):
            return {"ok": False, "error": "كود المهارة فارغ."}

        try:
            tree = ast.parse(python_code)
        except SyntaxError as exc:
            return {"ok": False, "error": f"خطأ نحوي في كود المهارة: {exc}"}

        defined_functions: List[str] = []
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                defined_functions.append(node.name)
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    root_mod = alias.name.split(".")[0].lower()
                    if root_mod in FORBIDDEN_MODULES:
                        return {
                            "ok": False,
                            "error": f"الاستيراد '{alias.name}' غير مسموح لأسباب أمنية.",
                        }
            elif isinstance(node, ast.ImportFrom) and node.module:
                root_mod = node.module.split(".")[0].lower()
                if root_mod in FORBIDDEN_MODULES:
                    return {
                        "ok": False,
                        "error": f"الاستيراد من '{node.module}' غير مسموح لأسباب أمنية.",
                    }
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name) and node.func.id in FORBIDDEN_CALLS:
                    return {
                        "ok": False,
                        "error": f"استدعاء الدالة '{node.func.id}' غير مسموح.",
                    }
                if isinstance(node.func, ast.Attribute) and node.func.attr in FORBIDDEN_CALLS:
                    return {
                        "ok": False,
                        "error": f"استدعاء الخاصية/الدالة '{node.func.attr}' غير مسموح.",
                    }

        if expected_func_name not in defined_functions:
            return {
                "ok": False,
                "error": f"الدالة المطلوبة '{expected_func_name}' غير موجودة في الكود.",
            }

        return {"ok": True, "functions": defined_functions}

    def _load_callable_from_file(self, file_path: Path, func_name: str) -> Optional[Callable[..., Any]]:
        if not file_path.exists():
            return None
        module_name = f"geolink_skill_{self._sanitize_name(file_path.stem)}"
        spec = importlib.util.spec_from_file_location(module_name, str(file_path))
        if spec is None or spec.loader is None:
            return None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        fn = getattr(module, func_name, None)
        return fn if callable(fn) else None

    def register_skill(
        self,
        skill_name: str,
        func_name: str,
        python_code: str,
        roles: Optional[List[str]] = None,
        description: str = "",
        source: str = "internal_adapted",
        license_name: str = "MIT",
        test_args: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """يفحص المهارة ويختبرها، ثم يعتمدها ويحفظها في السجل."""
        clean_skill = self._sanitize_name(skill_name)
        clean_func = (func_name or "").strip()
        assigned_roles = self._normalize_roles(roles)

        scan_res = self.scan_code(python_code, clean_func)
        if not scan_res.get("ok"):
            return {"ok": False, "error": scan_res.get("error", "فشل فحص الكود.")}

        target_file = self.skills_dir / f"{clean_skill}.py"
        try:
            target_file.write_text(python_code.strip() + "\n", encoding="utf-8")
            callable_fn = self._load_callable_from_file(target_file, clean_func)
            if callable_fn is None:
                target_file.unlink(missing_ok=True)
                return {"ok": False, "error": f"تعذر تحميل الدالة '{clean_func}'."}

            if isinstance(test_args, dict):
                test_out = callable_fn(**test_args)
                if isinstance(test_out, dict) and test_out.get("ok") is False:
                    target_file.unlink(missing_ok=True)
                    return {
                        "ok": False,
                        "error": f"فشل اختبار المهارة بمدخلات الاختبار: {test_out.get('error')}",
                    }
        except Exception as exc:
            target_file.unlink(missing_ok=True)
            return {"ok": False, "error": f"فشل اختبار أو تحميل المهارة: {exc}"}

        source_eval = self.evaluate_source(source=source, license_name=license_name)
        entry: Dict[str, Any] = {
            "name": clean_skill,
            "func_name": clean_func,
            "file_path": str(target_file),
            "roles": assigned_roles,
            "description": description.strip(),
            "verified": True,
            "source_evaluation": source_eval,
            "updated_at": self._now_iso(),
        }

        items = self._load_registry()
        items = [it for it in items if it.get("name") != clean_skill]
        items.append(entry)
        self._save_registry(items)

        return {"ok": True, "skill": entry}

    def list_skills(self, role: Optional[str] = None) -> List[Dict[str, Any]]:
        """يعيد المهارات المسجلة، ويمكن تصفيتها حسب الدور."""
        items = self._load_registry()
        if not role:
            return items
        clean_role = str(role).strip().lower()
        return [
            it for it in items
            if clean_role in (it.get("roles") or []) or "general" in (it.get("roles") or [])
        ]

    def get_callable_skills_for_role(self, role: str = "general") -> List[Callable[..., Any]]:
        """يعيد الدوال القابلة للاستدعاء والمعتمدة لدور محدد."""
        clean_role = (role or "general").strip().lower()
        callables: List[Callable[..., Any]] = []
        for item in self.list_skills(role=clean_role):
            if not item.get("verified"):
                continue
            fn = self._load_callable_from_file(Path(item["file_path"]), item["func_name"])
            if fn is not None:
                callables.append(fn)
        return callables

    def remove_skill(self, skill_name: str) -> bool:
        """يحذف مهارة من السجل وملفها إن وُجد."""
        clean_skill = self._sanitize_name(skill_name)
        items = self._load_registry()
        target = next((it for it in items if it.get("name") == clean_skill), None)
        remaining = [it for it in items if it.get("name") != clean_skill]
        if len(remaining) == len(items):
            return False
        self._save_registry(remaining)
        if target and target.get("file_path"):
            Path(target["file_path"]).unlink(missing_ok=True)
        return True
