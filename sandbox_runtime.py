"""Fail-closed Linux sandbox runner backed by Bubblewrap.

This module does not fall back to in-process or plain subprocess execution.
A live run is available only when Bubblewrap and its required namespaces work.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
import platform
try:
    import resource
except ImportError:  # pragma: no cover - unavailable on non-POSIX platforms
    resource = None
import selectors
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from typing import Any


@dataclass(frozen=True)
class SandboxPolicy:
    timeout_seconds: float = 10.0
    max_source_bytes: int = 64 * 1024
    max_output_bytes: int = 32 * 1024
    cpu_seconds: int = 10
    memory_bytes: int = 512 * 1024 * 1024
    max_processes: int = 16
    max_open_files: int = 64
    max_file_bytes: int = 4 * 1024 * 1024


class SandboxRunner:
    """Runs Python source in a network-isolated Bubblewrap namespace."""

    def __init__(
        self, policy: SandboxPolicy | None = None,
        *, python_executable: str | None = None,
    ) -> None:
        self.policy = policy or SandboxPolicy()
        self.python_executable = os.path.realpath(python_executable or sys.executable)
        self._validate_policy()
        self._bwrap = shutil.which("bwrap")

    def _validate_policy(self) -> None:
        p = self.policy
        if not isinstance(p.timeout_seconds, (int, float)) or isinstance(p.timeout_seconds, bool) or not 0.1 <= p.timeout_seconds <= 120:
            raise ValueError("timeout_seconds must be between 0.1 and 120")
        for name in ("max_source_bytes", "max_output_bytes", "cpu_seconds",
                     "memory_bytes", "max_processes", "max_open_files", "max_file_bytes"):
            value = getattr(p, name)
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError(f"{name} must be a positive integer")
        if p.max_source_bytes > 1024 * 1024 or p.max_output_bytes > 1024 * 1024:
            raise ValueError("source and output limits cannot exceed 1 MiB")

    def inspect(self) -> dict[str, Any]:
        if platform.system() != "Linux":
            return {"available": False, "backend": "bubblewrap", "reason": "linux_required"}
        if resource is None:
            return {"available": False, "backend": "bubblewrap", "reason": "posix_resource_limits_unavailable"}
        if not self._bwrap:
            return {"available": False, "backend": "bubblewrap", "reason": "bwrap_not_installed"}
        if not os.path.isabs(self.python_executable) or not os.path.isfile(self.python_executable):
            return {"available": False, "backend": "bubblewrap", "reason": "python_runtime_unavailable"}
        return {"available": True, "backend": "bubblewrap", "reason": None,
                "network_isolation": "requires_probe",
                "filesystem_policy": "read-only runtime mounts + writable temporary workspace"}

    def probe(self) -> dict[str, Any]:
        """Run a harmless probe to verify Bubblewrap namespaces on this host."""
        result = self.run_python("print('geolink-sandbox-probe')")
        return {
            "available": result.get("status") == "completed"
                         and result.get("stdout", "").strip() == "geolink-sandbox-probe",
            "backend": "bubblewrap",
            "reason": None if result.get("status") == "completed" else result.get("error", result.get("status")),
        }

    def _runtime_mounts(self) -> list[str]:
        candidates = [sys.prefix, sys.base_prefix, "/lib", "/lib64", "/usr/lib"]
        mounts: list[str] = []
        for candidate in candidates:
            mount_path = os.path.abspath(candidate)
            if os.path.isdir(mount_path) and mount_path not in mounts:
                mounts.append(mount_path)
            resolved = os.path.realpath(candidate)
            if os.path.isdir(resolved) and resolved not in mounts:
                mounts.append(resolved)
        executable = self.python_executable
        if not any(executable == mount or executable.startswith(mount.rstrip("/") + "/")
                   for mount in mounts):
            raise RuntimeError("python executable is outside the read-only runtime mounts")
        return mounts

    @staticmethod
    def _parents(path: str) -> list[str]:
        parts = Path(path).parts
        result = []
        current = ""
        for part in parts[:-1]:
            current += part if current == "/" else "/" + part
            if current and current != "/":
                result.append(current)
        return result

    def _command(self, workspace: str, script_path: str) -> list[str]:
        mounts = self._runtime_mounts()
        command = [
            self._bwrap, "--die-with-parent", "--new-session", "--unshare-all",
        ]
        directories = {"/workspace"}
        for mount in mounts:
            directories.update(self._parents(mount))
            directories.add(mount)
        for directory in sorted(directories, key=lambda item: (item.count("/"), item)):
            command.extend(["--dir", directory])
        for mount in mounts:
            command.extend(["--ro-bind", mount, mount])
        command.extend([
            "--proc", "/proc",
            "--dev", "/dev",
            "--tmpfs", "/tmp",
            "--bind", workspace, "/workspace",
            "--chdir", "/workspace",
            "--clearenv",
            "--setenv", "PATH", "/usr/bin:/bin",
            "--setenv", "HOME", "/tmp",
            "--setenv", "PYTHONNOUSERSITE", "1",
            "--setenv", "PYTHONDONTWRITEBYTECODE", "1",
            "--setenv", "PYTHONIOENCODING", "utf-8",
            "--",
            self.python_executable, "-I", script_path,
        ])
        return command

    def _limits(self) -> None:
        p = self.policy
        limits = (
            (resource.RLIMIT_CORE, 0),
            (resource.RLIMIT_CPU, p.cpu_seconds),
            (resource.RLIMIT_AS, p.memory_bytes),
            (resource.RLIMIT_FSIZE, p.max_file_bytes),
            (resource.RLIMIT_NOFILE, p.max_open_files),
        )
        for resource_id, requested in limits:
            _soft, hard = resource.getrlimit(resource_id)
            effective = requested if hard == resource.RLIM_INFINITY else min(requested, hard)
            resource.setrlimit(resource_id, (effective, effective))
        if hasattr(resource, "RLIMIT_NPROC"):
            _soft, hard = resource.getrlimit(resource.RLIMIT_NPROC)
            effective = p.max_processes if hard == resource.RLIM_INFINITY else min(p.max_processes, hard)
            resource.setrlimit(resource.RLIMIT_NPROC, (effective, effective))

    @staticmethod
    def _kill_group(process: subprocess.Popen[bytes]) -> None:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def run_python(self, source: str) -> dict[str, Any]:
        if not isinstance(source, str):
            return {"status": "invalid", "error": "source_must_be_text"}
        try:
            encoded = source.encode("utf-8")
        except UnicodeEncodeError:
            return {"status": "invalid", "error": "source_must_be_valid_utf8"}
        if len(encoded) > self.policy.max_source_bytes:
            return {"status": "invalid", "error": "source_too_large"}
        capability = self.inspect()
        if not capability["available"]:
            return {"status": "unavailable", "error": capability["reason"],
                    "backend": "bubblewrap"}
        try:
            with tempfile.TemporaryDirectory(prefix="geolink-sandbox-") as workspace:
                script = Path(workspace) / "main.py"
                script.write_bytes(encoded)
                script.chmod(0o600)
                command = self._command(workspace, "/workspace/main.py")
                process = subprocess.Popen(
                    command, stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    cwd=workspace, env={"PATH": "/usr/bin:/bin"},
                    close_fds=True, start_new_session=True,
                    preexec_fn=self._limits,
                )
                selector = selectors.DefaultSelector()
                stdout = bytearray()
                stderr = bytearray()
                selector.register(process.stdout, selectors.EVENT_READ, stdout)
                selector.register(process.stderr, selectors.EVENT_READ, stderr)
                deadline = time.monotonic() + self.policy.timeout_seconds
                failure = None
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        failure = "timeout"
                        self._kill_group(process)
                        break
                    for key, _ in selector.select(min(0.1, remaining)):
                        chunk = os.read(key.fileobj.fileno(), 4096)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                            continue
                        key.data.extend(chunk)
                        if len(stdout) + len(stderr) > self.policy.max_output_bytes:
                            failure = "output_limit_exceeded"
                            self._kill_group(process)
                            break
                    if failure:
                        break
                if failure:
                    for key in list(selector.get_map().values()):
                        try:
                            selector.unregister(key.fileobj)
                            key.fileobj.close()
                        except Exception:
                            pass
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    self._kill_group(process)
                    process.wait()
                return {
                    "status": failure or ("completed" if process.returncode == 0 else "failed"),
                    "returncode": process.returncode,
                    "stdout": stdout.decode("utf-8", errors="replace"),
                    "stderr": stderr.decode("utf-8", errors="replace"),
                    "backend": "bubblewrap",
                    "network_isolated": True,
                }
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            return {"status": "unavailable", "error": type(exc).__name__,
                    "backend": "bubblewrap"}


class SandboxWorkerError(RuntimeError):
    """Permanent sandbox task failure; unsafe fallback/retry is not permitted."""

    retryable = False


def create_sandbox_worker_handler(runner: Any):
    """Create an explicit WorkerDispatcher adapter for {source: str} payloads."""
    if not callable(getattr(runner, "run_python", None)):
        raise TypeError("runner must expose a callable run_python method")

    def handle(payload: dict[str, Any], context: Any) -> dict[str, Any]:
        if not isinstance(payload, dict) or set(payload) != {"source"}:
            raise SandboxWorkerError("sandbox.invalid_payload")
        if not isinstance(payload["source"], str):
            raise SandboxWorkerError("sandbox.invalid_source")
        result = runner.run_python(payload["source"])
        if not isinstance(result, dict) or result.get("status") != "completed":
            status = result.get("status", "invalid_result") if isinstance(result, dict) else "invalid_result"
            raise SandboxWorkerError("sandbox." + str(status)[:80])
        return result

    return handle
