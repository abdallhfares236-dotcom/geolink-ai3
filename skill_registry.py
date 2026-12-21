import ast
import hashlib
import inspect
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from approval_service import AuthenticatedApprovalService
from approval_store import ApprovalStore
from governance import GovernanceManager
from sandbox_runtime import SandboxRunner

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


class SandboxExecutionError(RuntimeError):
    """The isolation boundary failed; this must never count as an expected skill failure."""


class SkillRegistry:
    """
    سجل مركزي لإدارة المهارات المكيّفة، وفحصها أمنياً، واختبارها في بيئة معزولة (Sandbox)،
    وربطها بالأدوار المتخصصة وسجل التدقيق والموافقات البشرية.
    """

    def __init__(
        self,
        skills_dir: str = "custom_skills",
        registry_file: str = "workspace_data/skills_registry.json",
        sandbox_dir: str = "workspace_data/sandbox_skills",
        sandbox_registry_file: str = "workspace_data/sandbox_registry.json",
        governance: Optional[GovernanceManager] = None,
        sandbox_runner: Any = None,
        approval_service: Any = None,
    ):
        self.skills_dir = Path(skills_dir)
        self.registry_file = Path(registry_file)
        self.sandbox_dir = Path(sandbox_dir)
        self.sandbox_registry_file = Path(sandbox_registry_file)

        self.skills_dir.mkdir(parents=True, exist_ok=True)
        self.registry_file.parent.mkdir(parents=True, exist_ok=True)
        self.sandbox_dir.mkdir(parents=True, exist_ok=True)
        self.sandbox_registry_file.parent.mkdir(parents=True, exist_ok=True)

        self.governance = governance or GovernanceManager(base_dir=str(self.registry_file.parent))
        self.sandbox_runner = sandbox_runner if sandbox_runner is not None else SandboxRunner()
        if approval_service is None:
            approval_db = self.registry_file.parent / "approvals.sqlite3"
            approval_service = AuthenticatedApprovalService(ApprovalStore(str(approval_db)))
        if not callable(getattr(approval_service, "request", None)) or not callable(
            getattr(approval_service, "decide", None)
        ) or not callable(getattr(approval_service, "consume", None)):
            raise TypeError("approval_service must expose request, decide and consume")
        self.approval_service = approval_service

        if not self.registry_file.exists():
            self._save_registry_to(self.registry_file, [])
        if not self.sandbox_registry_file.exists():
            self._save_registry_to(self.sandbox_registry_file, [])

    @staticmethod
    def _now_iso() -> str:
        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _load_registry_from(path: Path) -> List[Dict[str, Any]]:
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, list):
                return raw
            if isinstance(raw, dict) and isinstance(raw.get("skills"), list):
                return raw["skills"]
            return []
        except Exception:
            return []

    @staticmethod
    def _save_registry_to(path: Path, items: List[Dict[str, Any]]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = path.with_suffix(f"{path.suffix}.tmp")
        tmp_path.write_text(
            json.dumps(items, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp_path.replace(path)

    def _load_registry(self) -> List[Dict[str, Any]]:
        return self._load_registry_from(self.registry_file)

    def _save_registry(self, items: List[Dict[str, Any]]) -> None:
        self._save_registry_to(self.registry_file, items)

    def _load_sandbox_registry(self) -> List[Dict[str, Any]]:
        return self._load_registry_from(self.sandbox_registry_file)

    def _save_sandbox_registry(self, items: List[Dict[str, Any]]) -> None:
        self._save_registry_to(self.sandbox_registry_file, items)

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

    @staticmethod
    def _signature_from_source(source: str, func_name: str) -> Optional[inspect.Signature]:
        """Recover a safe tool signature from AST without importing or evaluating the skill."""
        try:
            tree = ast.parse(source)
        except SyntaxError:
            return None
        target = next(
            (node for node in tree.body
             if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
             and node.name == func_name),
            None,
        )
        if target is None or target.args.posonlyargs or target.args.vararg or target.args.kwarg:
            return None

        type_map = {"str": str, "int": int, "float": float, "bool": bool,
                    "dict": dict, "list": list}
        def annotation_for(node: ast.expr | None) -> Any:
            if isinstance(node, ast.Name):
                return type_map.get(node.id, inspect.Parameter.empty)
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                return type_map.get(node.value, inspect.Parameter.empty)
            return inspect.Parameter.empty

        def default_for(node: ast.expr | None) -> Any:
            if node is None:
                return inspect.Parameter.empty
            try:
                return ast.literal_eval(node)
            except (ValueError, TypeError):
                return None

        parameters = []
        positional = target.args.args
        defaults_offset = len(positional) - len(target.args.defaults)
        for index, arg in enumerate(positional):
            default_node = (
                target.args.defaults[index - defaults_offset]
                if index >= defaults_offset else None
            )
            parameters.append(inspect.Parameter(
                arg.arg, inspect.Parameter.POSITIONAL_OR_KEYWORD,
                default=default_for(default_node),
                annotation=annotation_for(arg.annotation),
            ))
        for arg, default_node in zip(target.args.kwonlyargs, target.args.kw_defaults):
            parameters.append(inspect.Parameter(
                arg.arg, inspect.Parameter.KEYWORD_ONLY,
                default=default_for(default_node),
                annotation=annotation_for(arg.annotation),
            ))
        try:
            return inspect.Signature(parameters)
        except ValueError:
            return None

    def _load_callable_from_file(self, file_path: Path, func_name: str) -> Optional[Callable[..., Any]]:
        """Build a callable proxy; untrusted skill code is never imported in this process."""
        if not isinstance(func_name, str) or not func_name.isidentifier() or not file_path.is_file():
            return None
        try:
            resolved = file_path.resolve(strict=True)
            allowed_roots = (self.skills_dir.resolve(), self.sandbox_dir.resolve())
            if not any(resolved.is_relative_to(root) for root in allowed_roots):
                return None
            source = resolved.read_text(encoding="utf-8")
        except (OSError, UnicodeError, RuntimeError):
            return None
        scan = self.scan_code(source, func_name)
        if not scan.get("ok"):
            return None
        signature = self._signature_from_source(source, func_name)
        if signature is None:
            return None

        def invoke(**kwargs: Any) -> Any:
            try:
                args_json = json.dumps(kwargs, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                if len(args_json.encode("utf-8")) > 16 * 1024:
                    raise ValueError("skill arguments exceed the size limit")
            except (TypeError, ValueError, UnicodeEncodeError) as exc:
                raise ValueError("skill arguments must be bounded finite JSON") from exc

            marker = "__GEOLINK_SKILL_RESULT__"
            harness = (
                source
                + "\nimport json as __geolink_internal_json\n"
                + "__geolink_internal_args = __geolink_internal_json.loads("
                + repr(args_json)
                + ")\n"
                + "__geolink_internal_result = "
                + func_name
                + "(**__geolink_internal_args)\n"
                + "print("
                + repr(marker)
                + " + __geolink_internal_json.dumps(__geolink_internal_result, ensure_ascii=False, allow_nan=False))\n"
            )
            try:
                result = self.sandbox_runner.run_python(harness)
            except Exception as exc:
                raise SandboxExecutionError("isolated skill execution failed") from exc
            if not isinstance(result, dict) or result.get("status") != "completed":
                raise SandboxExecutionError("isolated skill execution is unavailable or failed")
            output = result.get("stdout")
            if not isinstance(output, str):
                raise SandboxExecutionError("isolated skill returned no valid result")
            encoded_result = next(
                (line[len(marker):] for line in reversed(output.splitlines()) if line.startswith(marker)),
                None,
            )
            if encoded_result is None:
                raise SandboxExecutionError("isolated skill returned no structured result")
            try:
                return json.loads(encoded_result)
            except (TypeError, ValueError) as exc:
                raise SandboxExecutionError("isolated skill returned invalid JSON") from exc

        invoke.__name__ = func_name
        invoke.__doc__ = f"Sandboxed GeoLink skill: {resolved.name}"
        invoke.__signature__ = signature
        invoke.__annotations__ = {
            parameter.name: parameter.annotation
            for parameter in signature.parameters.values()
            if parameter.annotation is not inspect.Parameter.empty
        }
        return invoke

    def run_sandbox_simulation(
        self,
        callable_fn: Callable[..., Any],
        test_cases: Optional[List[Dict[str, Any]]] = None,
    ) -> Dict[str, Any]:
        """
        يشغّل محاكاة واختبارات معزولة على دالة المهارة عبر عدة حالات ويعيد تقريراً مفصلاً.
        """
        cases = test_cases if isinstance(test_cases, list) and test_cases else [{}]
        results: List[Dict[str, Any]] = []
        all_passed = True

        for idx, case in enumerate(cases, start=1):
            case_name = str(case.get("name") or f"case_{idx}")
            kwargs = case.get("args") if isinstance(case.get("args"), dict) else {}
            expect_ok = case.get("expect_ok", True)

            t0 = time.perf_counter()
            try:
                out = callable_fn(**kwargs)
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                actual_ok = False if (isinstance(out, dict) and out.get("ok") is False) else True
                passed = actual_ok is bool(expect_ok)
                if not passed:
                    all_passed = False
                results.append(
                    {
                        "case": case_name,
                        "passed": passed,
                        "actual_ok": actual_ok,
                        "expected_ok": bool(expect_ok),
                        "elapsed_ms": elapsed_ms,
                        "output_preview": str(out)[:400],
                    }
                )
            except Exception as exc:
                elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
                passed = (
                    False if isinstance(exc, SandboxExecutionError)
                    else bool(expect_ok) is False
                )
                if not passed:
                    all_passed = False
                results.append(
                    {
                        "case": case_name,
                        "passed": passed,
                        "actual_ok": False,
                        "expected_ok": bool(expect_ok),
                        "elapsed_ms": elapsed_ms,
                        "error": str(exc),
                    }
                )

        return {
            "passed": all_passed,
            "total_cases": len(results),
            "passed_cases": sum(1 for r in results if r.get("passed")),
            "results": results,
        }

    def stage_skill(
        self,
        skill_name: str,
        func_name: str,
        python_code: str,
        roles: Optional[List[str]] = None,
        description: str = "",
        source: str = "internal_adapted",
        license_name: str = "MIT",
        test_cases: Optional[List[Dict[str, Any]]] = None,
        actor_role: str = "coder",
    ) -> Dict[str, Any]:
        """
        يضع المهارة ويختبرها في بيئة معزولة (Sandbox) دون إضافتها بعد إلى السجل المعتمد.
        """
        clean_skill = self._sanitize_name(skill_name)
        clean_func = (func_name or "").strip()
        assigned_roles = self._normalize_roles(roles)

        scan_res = self.scan_code(python_code, clean_func)
        if not scan_res.get("ok"):
            self.governance.log_audit(
                actor_role=actor_role,
                action="stage_skill",
                status="rejected_scan",
                target=clean_skill,
                details={"error": scan_res.get("error")},
            )
            return {"ok": False, "error": scan_res.get("error", "فشل فحص الكود.")}

        staged_file = self.sandbox_dir / f"{clean_skill}.py"
        try:
            staged_file.write_text(python_code.strip() + "\n", encoding="utf-8")
            callable_fn = self._load_callable_from_file(staged_file, clean_func)
            if callable_fn is None:
                staged_file.unlink(missing_ok=True)
                return {"ok": False, "error": f"تعذر تحميل الدالة '{clean_func}' في بيئة العزل."}

            sim_report = self.run_sandbox_simulation(callable_fn, test_cases=test_cases)
        except Exception as exc:
            staged_file.unlink(missing_ok=True)
            return {"ok": False, "error": f"فشل تحميل أو محاكاة المهارة في العزل: {exc}"}

        if not sim_report.get("passed"):
            staged_file.unlink(missing_ok=True)
            self.governance.log_audit(
                actor_role=actor_role, action="stage_skill",
                status="sandbox_failed", target=clean_skill,
                details={"passed_cases": sim_report.get("passed_cases"),
                         "total_cases": sim_report.get("total_cases")},
            )
            return {"ok": False, "status": "sandbox_failed",
                    "error": "لم تجتز المهارة التنفيذ المعزول والاختبارات؛ لم تُسجّل كمهارة مرحلية.",
                    "simulation": sim_report}

        source_eval = self.evaluate_source(source=source, license_name=license_name)
        staged_entry: Dict[str, Any] = {
            "name": clean_skill,
            "sha256": hashlib.sha256(staged_file.read_bytes()).hexdigest(),
            "func_name": clean_func,
            "sandbox_file_path": str(staged_file),
            "roles": assigned_roles,
            "description": description.strip(),
            "sandbox_passed": bool(sim_report.get("passed")),
            "simulation": sim_report,
            "source_evaluation": source_eval,
            "staged_by": actor_role,
            "staged_at": self._now_iso(),
        }

        staged_items = self._load_sandbox_registry()
        staged_items = [it for it in staged_items if it.get("name") != clean_skill]
        staged_items.append(staged_entry)
        self._save_sandbox_registry(staged_items)

        self.governance.log_audit(
            actor_role=actor_role,
            action="stage_skill",
            status="passed" if staged_entry["sandbox_passed"] else "failed_simulation",
            target=clean_skill,
            details={
                "passed_cases": sim_report.get("passed_cases"),
                "total_cases": sim_report.get("total_cases"),
            },
        )
        return {"ok": True, "staged_skill": staged_entry}

    def list_staged_skills(self) -> List[Dict[str, Any]]:
        """يعيد المهارات الموجودة في بيئة الاختبار المعزولة (Sandbox)."""
        return self._load_sandbox_registry()

    def _read_verified_staged_code(self, staged: Dict[str, Any]) -> str:
        staged_file = Path(staged.get("sandbox_file_path", ""))
        if not staged_file.is_file():
            raise FileNotFoundError("staged skill file is missing")
        resolved = staged_file.resolve(strict=True)
        if not resolved.is_relative_to(self.sandbox_dir.resolve()):
            raise ValueError("staged skill path escapes sandbox directory")
        code_bytes = resolved.read_bytes()
        digest = hashlib.sha256(code_bytes).hexdigest()
        if not isinstance(staged.get("sha256"), str) or digest != staged["sha256"]:
            raise ValueError("staged skill content changed")
        code_text = code_bytes.decode("utf-8")
        if not self.scan_code(code_text, staged.get("func_name", "")).get("ok"):
            raise ValueError("staged skill content failed validation")
        return code_text

    @staticmethod
    def _skill_approval_binding(
        skill_name: str, staged: Dict[str, Any],
    ) -> tuple[Dict[str, Any], Dict[str, Any]]:
        arguments = {
            "skill_name": skill_name,
            "sha256": staged["sha256"],
        }
        definition = {
            "name": "skill.promote",
            "version": 1,
            "func_name": staged.get("func_name", ""),
            "roles": staged.get("roles") or ["general"],
            "description": staged.get("description") or "",
            "source_evaluation": staged.get("source_evaluation") or {},
        }
        return arguments, definition

    def request_staged_skill_approval(
        self, skill_name: str, actor_role: str = "coder",
    ) -> Dict[str, Any]:
        clean_skill = self._sanitize_name(skill_name)
        staged_items = self._load_sandbox_registry()
        staged = next((it for it in staged_items if it.get("name") == clean_skill), None)
        if not staged or not staged.get("sandbox_passed"):
            return {"ok": False, "status": "not_eligible"}
        try:
            self._read_verified_staged_code(staged)
        except (OSError, UnicodeError, RuntimeError, ValueError):
            return {"ok": False, "status": "content_invalid"}

        existing_id = staged.get("approval_request_id")
        if isinstance(existing_id, str):
            existing = self.approval_service.store.get_request(existing_id)
            if (
                existing
                and existing.get("tool_name") == "skill.promote"
                and existing.get("actor_role") == actor_role
                and existing.get("requested_by") == "geolink:skill-registry"
                and existing.get("status") in {"pending", "approved"}
            ):
                return {"ok": True, "status": existing["status"], "request_id": existing_id}

        arguments, definition = self._skill_approval_binding(clean_skill, staged)
        try:
            request = self.approval_service.request(
                tool_name="skill.promote",
                actor_role=actor_role,
                requested_by="geolink:skill-registry",
                arguments=arguments,
                definition=definition,
                ttl_seconds=900,
            )
        except (TypeError, ValueError, OSError):
            return {"ok": False, "status": "approval_store_unavailable"}

        staged["approval_request_id"] = request["request_id"]
        self._save_sandbox_registry(staged_items)
        return {"ok": True, "status": "pending", "request_id": request["request_id"]}

    def decide_skill_approval(
        self, request_id: str, *, decision: str, reason: str = "",
    ) -> Dict[str, Any]:
        request = self.approval_service.store.get_request(request_id)
        if not request or request.get("tool_name") != "skill.promote":
            return {"ok": False, "status": "not_found"}
        return self.approval_service.decide(request_id, decision=decision, reason=reason)

    def list_skill_approval_requests(
        self, *, status: str | None = None, limit: int = 50,
    ) -> List[Dict[str, Any]]:
        return [
            item for item in self.approval_service.list_requests(status=status, limit=limit)
            if item.get("tool_name") == "skill.promote"
        ]

    def promote_staged_skill(
        self,
        skill_name: str,
        actor_role: str = "admin",
        require_human_approval: bool = True,
        approval_note: str = "",
        approval_request_id: str | None = None,
    ) -> Dict[str, Any]:
        """
        يرقّي مهارة مختبرة في بيئة العزل إلى السجل المعتمد بعد التحقق من نجاح المحاكاة
        والموافقة البشرية عند تفعيلها.
        """
        clean_skill = self._sanitize_name(skill_name)
        staged_items = self._load_sandbox_registry()
        staged = next((it for it in staged_items if it.get("name") == clean_skill), None)
        if not staged:
            return {"ok": False, "error": f"المهارة '{clean_skill}' غير موجودة في بيئة العزل."}

        if not staged.get("sandbox_passed"):
            return {
                "ok": False,
                "error": "لا يمكن ترقية مهارة لم تجتز اختبارات بيئة العزل (sandbox_passed=False).",
            }

        if not approval_request_id:
            existing_id = staged.get("approval_request_id")
            existing = (
                self.approval_service.store.get_request(existing_id)
                if isinstance(existing_id, str) else None
            )
            if existing and existing.get("status") == "approved":
                approval_request_id = existing_id
            else:
                request = self.request_staged_skill_approval(clean_skill, actor_role=actor_role)
                return {
                    "ok": False,
                    "status": request.get("status", "approval_unavailable"),
                    "approval_request": request,
                    "error": "تم تسجيل طلب اعتماد دائم؛ لا تُفعّل المهارة قبل اعتماد موثوق.",
                }

        try:
            code_text = self._read_verified_staged_code(staged)
        except ValueError as exc:
            status = "content_changed" if "changed" in str(exc) else "content_invalid"
            return {"ok": False, "status": status,
                    "error": "تغير محتوى المهارة أو فشل التحقق النهائي منها."}
        except (OSError, UnicodeError, RuntimeError):
            return {"ok": False, "status": "content_invalid",
                    "error": "تعذر التحقق من ملف المهارة."}

        staged_file = Path(staged.get("sandbox_file_path", ""))
        arguments, definition = self._skill_approval_binding(clean_skill, staged)
        consumed = self.approval_service.consume(
            approval_request_id,
            tool_name="skill.promote",
            actor_role=actor_role,
            actor_id="geolink:skill-registry",
            arguments=arguments,
            definition=definition,
        )
        if not consumed.get("ok"):
            return {"ok": False, "status": "approval_" + str(consumed.get("status", "denied")),
                    "error": "الموافقة غير صالحة لهذه النسخة أو انتهت أو استُخدمت سابقاً."}

        target_file = self.skills_dir / f"{clean_skill}.py"
        target_file.write_text(code_text, encoding="utf-8")

        entry: Dict[str, Any] = {
            "name": clean_skill,
            "func_name": staged["func_name"],
            "file_path": str(target_file),
            "roles": staged.get("roles") or ["general"],
            "description": staged.get("description") or "",
            "verified": True,
            "promoted_from_sandbox": True,
            "source_evaluation": staged.get("source_evaluation") or self.evaluate_source("sandbox_promoted"),
            "updated_at": self._now_iso(),
        }

        items = self._load_registry()
        items = [it for it in items if it.get("name") != clean_skill]
        items.append(entry)
        self._save_registry(items)

        remaining_staged = [it for it in staged_items if it.get("name") != clean_skill]
        self._save_sandbox_registry(remaining_staged)
        staged_file.unlink(missing_ok=True)

        self.governance.log_audit(
            actor_role=actor_role,
            action="promote_skill",
            status="ok",
            target=clean_skill,
            details={"roles": entry["roles"], "note": approval_note},
            requires_approval=require_human_approval,
        )
        return {"ok": True, "skill": entry}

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
        actor_role: str = "coder",
        require_approval_if_exists: bool = True,
    ) -> Dict[str, Any]:
        """Stage a skill for isolated testing; never activate generated code directly."""
        cases = [{"name": "register_skill_check", "args": test_args or {}, "expect_ok": True}]
        result = self.stage_skill(
            skill_name=skill_name,
            func_name=func_name,
            python_code=python_code,
            roles=roles,
            description=description,
            source=source,
            license_name=license_name,
            test_cases=cases,
            actor_role=actor_role,
        )
        if result.get("ok"):
            result["status"] = "staged_for_review"
        return result

    def discover_portable_skills(self) -> Dict[str, Any]:
        """Discover Agent Skills metadata without activating or granting tools."""
        from agent_skill_spec import discover_agent_skills

        return discover_agent_skills(self.skills_dir)

    def load_portable_skill(self, skill_name: str) -> Dict[str, Any]:
        """Load one reviewed SKILL.md body on demand; bundled scripts are never executed."""
        from agent_skill_spec import parse_agent_skill

        clean_name = str(skill_name or "").strip()
        if not clean_name or clean_name != Path(clean_name).name:
            raise ValueError("invalid skill name")
        manifest = parse_agent_skill(
            self.skills_dir / clean_name,
            root_dir=self.skills_dir,
            include_instructions=True,
        )
        return manifest.to_dict(include_instructions=True)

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

    def remove_skill(self, skill_name: str, actor_role: str = "admin") -> bool:
        """يحذف مهارة من السجل وملفها إن وُجد ويسجل ذلك في سجل التدقيق."""
        clean_skill = self._sanitize_name(skill_name)
        items = self._load_registry()
        target = next((it for it in items if it.get("name") == clean_skill), None)
        remaining = [it for it in items if it.get("name") != clean_skill]
        if len(remaining) == len(items):
            return False
        self._save_registry(remaining)
        if target and target.get("file_path"):
            Path(target["file_path"]).unlink(missing_ok=True)
        self.governance.log_audit(
            actor_role=actor_role,
            action="modify_skill",
            status="removed",
            target=clean_skill,
            requires_approval=True,
        )
        return True
