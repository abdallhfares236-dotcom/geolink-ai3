from __future__ import annotations

import ast
import base64
import json
import os
from typing import Any
import urllib.error
import urllib.request


PROTECTED_PATHS = {
    ".github/workflows/ci.yml",
    ".env",
    "requirements.txt",
}


class GitHubSelfEvolver:
    """أداة آمنة لتمكين الوكيل من قراءة وتطوير ملفات المستودع على GitHub."""

    def __init__(
        self,
        token: str | None = None,
        repo: str | None = None,
        branch: str | None = None,
    ) -> None:
        self.token = (token or os.getenv("GITHUB_TOKEN", "")).strip()
        self.repo = (repo or os.getenv("GITHUB_REPO", "")).strip()
        self.branch = (branch or os.getenv("GITHUB_BRANCH", "main")).strip() or "main"

    @property
    def is_configured(self) -> bool:
        return bool(self.token and self.repo and "/" in self.repo)

    def _request(self, method: str, endpoint: str, payload: dict[str, Any] | None = None) -> dict[str, Any]:
        url = f"https://api.github.com/repos/{self.repo}/{endpoint.lstrip('/')}"
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "GeoLink-Self-Evolver/1.0",
        }
        data = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            data = json.dumps(payload).encode("utf-8")

        req = urllib.request.Request(url, data=data, headers=headers, method="POST" if method == "POST" else method)
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            return json.loads(raw) if raw else {}

    def read_file(self, file_path: str) -> tuple[str, str]:
        """إرجاع (محتوى الملف النصي, sha الحالي للملف)."""
        clean_path = file_path.strip().lstrip("/")
        data = self._request("GET", f"contents/{clean_path}?ref={self.branch}")
        sha = str(data.get("sha", ""))
        encoded = str(data.get("content", "")).replace("\n", "")
        content = base64.b64decode(encoded).decode("utf-8") if encoded else ""
        return content, sha

    def validate_code(self, file_path: str, new_content: str) -> tuple[bool, str]:
        """التحقق من سلامة الكود قبل رفعه لمنع تعطّل التطبيق."""
        clean_path = file_path.strip().lstrip("/")
        if clean_path in PROTECTED_PATHS:
            return False, f"الملف `{clean_path}` محمي ولا يُسمح بتعديله تلقائياً."
        if len(new_content.strip()) < 20:
            return False, "المحتوى الجديد قصير جداً؛ تم الرفض لحماية الملف من المسح."
        if clean_path.endswith(".py"):
            try:
                ast.parse(new_content)
            except SyntaxError as exc:
                return False, f"خطأ صياغة Python في السطر {exc.lineno}: {exc.msg}"
        if clean_path.endswith(".json"):
            try:
                json.loads(new_content)
            except json.JSONDecodeError as exc:
                return False, f"خطأ تنسيق JSON: {exc.msg}"
        return True, "تم التحقق من سلامة الكود بنجاح."

    def update_or_create_file(
        self,
        file_path: str,
        new_content: str,
        commit_message: str,
    ) -> dict[str, Any]:
        """تحديث أو إنشاء ملف في المستودع بعد التحقق من سلامته."""
        if not self.is_configured:
            return {
                "ok": False,
                "error": "إعدادات GitHub غير مكتملة (تأكد من GITHUB_TOKEN و GITHUB_REPO في Render).",
            }

        clean_path = file_path.strip().lstrip("/")
        valid, reason = self.validate_code(clean_path, new_content)
        if not valid:
            return {"ok": False, "error": reason}

        sha: str | None = None
        try:
            _, sha = self.read_file(clean_path)
        except urllib.error.HTTPError as err:
            if err.code != 404:
                return {"ok": False, "error": f"فشل قراءة الملف من GitHub ({err.code})."}

        payload: dict[str, Any] = {
            "message": commit_message.strip() or f"chore(self-evo): update {clean_path}",
            "content": base64.b64encode(new_content.encode("utf-8")).decode("utf-8"),
            "branch": self.branch,
        }
        if sha:
            payload["sha"] = sha

        try:
            res = self._request("PUT", f"contents/{clean_path}", payload)
            commit_sha = res.get("commit", {}).get("sha", "")[:7]
            return {
                "ok": True,
                "file": clean_path,
                "commit_sha": commit_sha,
                "message": f"تم رفع التعديل إلى `{clean_path}` بنجاح (Commit: `{commit_sha}`).",
            }
        except urllib.error.HTTPError as err:
            err_body = err.read().decode("utf-8", errors="ignore")
            return {"ok": False, "error": f"خطأ GitHub API ({err.code}): {err_body[:200]}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)[:200]}
