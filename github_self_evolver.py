from __future__ import annotations

import ast
import base64
import json
import os
import re
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request


PROTECTED_PATHS = {
    ".github/workflows/ci.yml",
    ".env",
    "requirements.txt",
    "app.py",
    "src/app.py",
}


def _strip_control_chars(value: str | None) -> str:
    """إزالة أحرف التحكم والأسطر الجديدة والمسافات الزائدة بأمان."""
    if not value:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value))
    return re.sub(r"\s+", " ", cleaned).strip().strip("'\"")


def _clean_token(value: str | None) -> str:
    """استخلاص رمز GitHub نظيف خالٍ من أي فراغات أو نصوص دخيلة."""
    raw = re.sub(r"[\s\r\n\t'\"]+", "", str(value or ""))
    match = re.search(r"((?:github_pat_|ghp_|gho_|ghs_|ghu_)[A-Za-z0-9_]+)", raw)
    return match.group(1) if match else raw


def _clean_repo(value: str | None) -> str:
    """استخلاص اسم المستودع بصيغة owner/repo فقط."""
    cleaned = _strip_control_chars(value)
    cleaned = re.sub(r"^https?://github\.com/", "", cleaned, flags=re.IGNORECASE)
    cleaned = cleaned.removesuffix(".git").strip("/")
    match = re.search(r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", cleaned)
    return match.group(1) if match else ""


def _clean_branch(value: str | None) -> str:
    """ضمان أن اسم الفرع صالح ولا يحتوي على فراغات أو مقاطع كود أو روابط."""
    cleaned = _strip_control_chars(value)
    if (
        not cleaned
        or " " in cleaned
        or "=" in cleaned
        or "http" in cleaned.lower()
        or cleaned.lower() == "main"
        or not re.fullmatch(r"[A-Za-z0-9_./-]+", cleaned)
        or ".." in cleaned
        or "//" in cleaned
        or cleaned.startswith("/")
        or cleaned.endswith(("/", "."))
    ):
        return ""
    return cleaned


def _clean_path(file_path: str | None) -> str:
    """تنظيف مسار الملف داخل المستودع ومنع المسارات الفارغة أو غير الصالحة."""
    cleaned = _strip_control_chars(file_path).replace("\\", "/").lstrip("/")
    cleaned = re.sub(r"/+", "/", cleaned)
    return cleaned


def _safe_commit_message(msg: str | None, fallback: str) -> str:
    """تنظيف رسالة Commit وجعلها سطراً واحداً واضحاً."""
    cleaned = _strip_control_chars(msg)
    if not cleaned or len(cleaned) > 120:
        return _strip_control_chars(fallback)[:120]
    return cleaned


class GitHubSelfEvolver:
    """أداة آمنة ومتينة لتمكين الوكيل من قراءة وتطوير ملفات المستودع على GitHub."""

    def __init__(
        self,
        token: str | None = None,
        repo: str | None = None,
        branch: str | None = None,
        max_retries: int = 3,
        default_skill_file: str = "geolink_evolved_skills.py",
    ) -> None:
        env_token = token if token is not None else os.getenv("GITHUB_TOKEN", "")
        env_repo = (
            repo
            if repo is not None
            else (os.getenv("GITHUB_REPO") or os.getenv("GITHUB_REPOSITORY") or "")
        )
        # Fail closed: autonomous writes default to the dedicated recovery branch, never main.
        env_branch = branch if branch is not None else os.getenv(
            "GITHUB_BRANCH", "recovery/phase-0-1-baseline"
        )

        self.token = _clean_token(env_token)
        self.repo = _clean_repo(env_repo)
        self.branch = _clean_branch(env_branch)
        self.max_retries = max(1, int(max_retries))
        self.default_skill_file = _clean_path(default_skill_file) or "geolink_evolved_skills.py"

    @property
    def is_configured(self) -> bool:
        """التحقق من توفر التوكن واسم المستودع بصيغة صحيحة."""
        return bool(
            self.token
            and self.repo
            and "/" in self.repo
            and self.branch
            and self.branch.lower() != "main"
        )

    def _build_url(self, endpoint: str, query_params: dict[str, str] | None = None) -> str:
        """بناء رابط GitHub API مشفّر وخالٍ تماماً من أحرف التحكم."""
        clean_endpoint = _clean_path(endpoint)
        base_url = f"https://api.github.com/repos/{self.repo}/{clean_endpoint}"
        if query_params:
            sanitized_params = {
                _strip_control_chars(k): _strip_control_chars(v)
                for k, v in query_params.items()
                if _strip_control_chars(k) and _strip_control_chars(v)
            }
            if sanitized_params:
                base_url = f"{base_url}?{urllib.parse.urlencode(sanitized_params)}"

        if any(ord(ch) < 32 or ord(ch) == 127 for ch in base_url):
            raise ValueError("تم اكتشاف حرف تحكم غير صالح في رابط GitHub API.")
        return base_url

    def _request(
        self,
        method: str,
        endpoint: str,
        payload: dict[str, Any] | None = None,
        query_params: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """إرسال طلب إلى GitHub API مع إعادة المحاولة التلقائية عند الأعطال المؤقتة."""
        if not self.is_configured:
            raise RuntimeError("إعدادات GitHub غير مكتملة (GITHUB_TOKEN أو GITHUB_REPO).")

        url = self._build_url(endpoint, query_params=query_params)
        verb = _strip_control_chars(method).upper() or "GET"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "GeoLink-Self-Evolver/2.2",
        }
        data: bytes | None = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")

        last_error: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            try:
                req = urllib.request.Request(url, data=data, headers=headers, method=verb)
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read().decode("utf-8")
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as err:
                last_error = err
                if err.code in (429, 500, 502, 503, 504) and attempt < self.max_retries:
                    time.sleep(0.8 * attempt)
                    continue
                raise
            except (urllib.error.URLError, TimeoutError, ValueError) as exc:
                last_error = exc
                if attempt < self.max_retries:
                    time.sleep(0.8 * attempt)
                    continue
                raise

        if last_error:
            raise last_error
        return {}

    def read_file(self, file_path: str) -> tuple[str, str]:
        """إرجاع (محتوى الملف النصي, sha الحالي للملف)."""
        clean_path = _clean_path(file_path)
        if not clean_path:
            raise ValueError("مسار الملف فارغ أو غير صالح.")

        data = self._request(
            "GET",
            f"contents/{clean_path}",
            query_params={"ref": self.branch},
        )
        sha = str(data.get("sha", "")).strip()
        encoded = str(data.get("content", "")).replace("\n", "").strip()
        content = base64.b64decode(encoded).decode("utf-8") if encoded else ""
        return content, sha

    def validate_code(
        self,
        file_path: str,
        new_content: str,
        previous_content: str | None = None,
    ) -> tuple[bool, str]:
        """التحقق من سلامة الكود قبل رفعه لمنع تعطّل التطبيق."""
        clean_path = _clean_path(file_path)
        if not clean_path:
            return False, "مسار الملف غير صالح."
        if clean_path in PROTECTED_PATHS:
            return False, f"الملف `{clean_path}` محمي ولا يُسمح بتعديله تلقائياً."
        if not isinstance(new_content, str) or len(new_content.strip()) < 10:
            return False, "المحتوى الجديد قصير جداً أو فارغ؛ تم الرفض لحماية الملف."

        if (
            clean_path != self.default_skill_file
            and previous_content
            and len(previous_content) > 400
            and len(new_content.strip()) < 120
        ):
            return False, "تم رفض التعديل لأن المحتوى الجديد أصغر بكثير من المحتوى السابق للملف."

        if clean_path.endswith(".py"):
            try:
                ast.parse(new_content)
            except SyntaxError as exc:
                return False, f"خطأ صياغة Python في السطر {exc.lineno}: {exc.msg}"

        if clean_path.endswith(".json"):
            try:
                json.loads(new_content)
            except json.JSONDecodeError as exc:
                return False, f"خطأ تنسيق JSON في السطر {exc.lineno}: {exc.msg}"

        return True, "تم التحقق من سلامة الكود بنجاح."

    def update_or_create_file(
        self,
        file_path: str,
        new_content: str,
        commit_message: str,
    ) -> dict[str, Any]:
        """تحديث أو إنشاء ملف في المستودع مع معالجة التعارضات والتحقق من السلامة."""
        if not self.is_configured:
            return {
                "ok": False,
                "committed": False,
                "error": "إعدادات GitHub غير مكتملة (تأكد من GITHUB_TOKEN و GITHUB_REPO).",
            }

        clean_path = _clean_path(file_path)
        if not clean_path:
            return {"ok": False, "committed": False, "error": "مسار الملف غير صالح."}

        previous_content: str | None = None
        sha: str | None = None
        try:
            previous_content, sha = self.read_file(clean_path)
        except urllib.error.HTTPError as err:
            if err.code != 404:
                err_body = err.read().decode("utf-8", errors="ignore")
                return {
                    "ok": False,
                    "committed": False,
                    "error": f"فشل قراءة الملف من GitHub ({err.code}): {err_body[:180]}",
                }
        except Exception as exc:
            return {"ok": False, "committed": False, "error": f"خطأ أثناء قراءة الملف: {str(exc)[:180]}"}

        valid, reason = self.validate_code(clean_path, new_content, previous_content=previous_content)
        if not valid:
            return {"ok": False, "committed": False, "error": reason}

        if previous_content is not None and previous_content.strip() == new_content.strip():
            return {
                "ok": True,
                "committed": False,
                "file": clean_path,
                "commit_sha": sha[:7] if sha else "",
                "unchanged": True,
                "message": f"المحتوى في `{clean_path}` مطابق للأصل؛ لم يحتج إلى Commit جديد.",
            }

        safe_msg = _safe_commit_message(commit_message, f"chore(self-evo): update {clean_path}")
        encoded_content = base64.b64encode(new_content.encode("utf-8")).decode("utf-8")

        for attempt in range(1, 3):
            payload: dict[str, Any] = {
                "message": safe_msg,
                "content": encoded_content,
                "branch": self.branch,
            }
            if sha:
                payload["sha"] = sha

            try:
                res = self._request("PUT", f"contents/{clean_path}", payload=payload)
                commit_sha = str(res.get("commit", {}).get("sha", ""))[:7]
                return {
                    "ok": True,
                    "committed": True,
                    "file": clean_path,
                    "commit_sha": commit_sha,
                    "message": f"تم رفع التعديل إلى `{clean_path}` بنجاح (Commit: `{commit_sha}`).",
                }
            except urllib.error.HTTPError as err:
                err_body = err.read().decode("utf-8", errors="ignore")
                if err.code == 409 and attempt == 1:
                    try:
                        _, sha = self.read_file(clean_path)
                        continue
                    except Exception:
                        pass
                return {
                    "ok": False,
                    "committed": False,
                    "error": f"خطأ GitHub API ({err.code}): {err_body[:200]}",
                }
            except Exception as exc:
                return {"ok": False, "committed": False, "error": str(exc)[:200]}

        return {"ok": False, "committed": False, "error": "تعذّر إتمام الرفع بعد محاولة حل التعارض."}

    def commit_and_push_skill(
        self,
        skill_code: str,
        commit_message: str = "GeoLink AI Auto-Evolution",
        file_path: str | None = None,
    ) -> dict[str, Any]:
        """واجهة متوافقة مع GeoLinkOrchestrator لحفظ ورفع المهارة الجديدة إلى GitHub."""
        target = _clean_path(file_path) or self.default_skill_file
        clean_code = (skill_code or "").strip()
        if not clean_code:
            return {"ok": False, "committed": False, "error": "كود المهارة فارغ."}

        existing_code = ""
        if self.is_configured:
            try:
                existing_code, _ = self.read_file(target)
            except urllib.error.HTTPError as err:
                if err.code != 404:
                    existing_code = ""
            except Exception:
                existing_code = ""

        if existing_code.strip():
            if clean_code in existing_code:
                final_content = existing_code
            else:
                final_content = f"{existing_code.rstrip()}\n\n\n{clean_code}\n"
        else:
            final_content = (
                "from __future__ import annotations\n\n"
                "\"\"\"مهارات مطوّرة تلقائياً لمنظومة GeoLink AI.\"\"\"\n\n"
                f"{clean_code}\n"
            )

        return self.update_or_create_file(
            file_path=target,
            new_content=final_content,
            commit_message=commit_message,
        )
