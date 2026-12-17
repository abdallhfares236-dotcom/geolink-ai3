from __future__ import annotations

import ast
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
NON_PYTHON_PY_FILES = {"geolink_autonomous_night_shift.py"}
REQUIRED_FILES = (
    "app.py",
    "agent_engine.py",
    "governance.py",
    "model_gateway.py",
    "memory_store.py",
    "task_and_chat_manager.py",
    "tools.py",
)


def test_required_application_files_exist() -> None:
    missing = [name for name in REQUIRED_FILES if not (ROOT / name).is_file()]
    assert not missing, f"Required application files are missing: {missing}"


def test_python_sources_parse_without_execution() -> None:
    files = sorted(ROOT.rglob("*.py"))
    parse_errors: list[str] = []
    for path in files:
        if any(part in {".git", ".venv", "venv", "__pycache__"} for part in path.parts):
            continue
        if path.name in NON_PYTHON_PY_FILES:
            continue
        try:
            ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        except (SyntaxError, UnicodeDecodeError) as exc:
            parse_errors.append(f"{path.relative_to(ROOT)}: {exc}")
    assert not parse_errors, "\n".join(parse_errors)


def test_operational_state_files_are_valid_json_without_exposing_contents() -> None:
    state_dir = ROOT / "state"
    if not state_dir.exists():
        return
    for path in state_dir.glob("*.json"):
        parsed = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(parsed, (dict, list)), f"{path.name} must contain a JSON object or array"
