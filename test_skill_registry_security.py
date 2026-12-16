from governance import GovernanceManager
from skill_registry import SkillRegistry


class FakeSandbox:
    def __init__(self, result=None):
        self.result = result or {
            "status": "completed",
            "stdout": '__GEOLINK_SKILL_RESULT__{"value": 7}\n',
        }
        self.calls = []

    def run_python(self, source):
        self.calls.append(source)
        return self.result


def make_registry(tmp_path, runner, approval_service=None):
    return SkillRegistry(
        skills_dir=str(tmp_path / "skills"),
        registry_file=str(tmp_path / "state" / "skills.json"),
        sandbox_dir=str(tmp_path / "sandbox"),
        sandbox_registry_file=str(tmp_path / "state" / "staged.json"),
        governance=GovernanceManager(str(tmp_path / "state" / "governance")),
        sandbox_runner=runner,
        approval_service=approval_service,
    )


def test_skill_callable_executes_only_through_sandbox(tmp_path):
    runner = FakeSandbox()
    registry = make_registry(tmp_path, runner)
    path = registry.skills_dir / "example.py"
    path.write_text("def calculate():\n    return 7\n", encoding="utf-8")
    registry._save_registry([{
        "name": "example", "func_name": "calculate",
        "file_path": str(path), "roles": ["general"], "verified": True,
    }])

    funcs = registry.get_callable_skills_for_role("general")
    assert len(funcs) == 1
    assert funcs[0]() == {"value": 7}
    assert len(runner.calls) == 1
    assert "def calculate" in runner.calls[0]
    assert "__GEOLINK_SKILL_RESULT__" in runner.calls[0]


def test_skill_callable_fails_closed_when_sandbox_is_unavailable(tmp_path):
    runner = FakeSandbox({"status": "unavailable", "error": "bwrap_not_installed"})
    registry = make_registry(tmp_path, runner)
    path = registry.skills_dir / "example.py"
    path.write_text("def calculate():\n    return 7\n", encoding="utf-8")
    registry._save_registry([{
        "name": "example", "func_name": "calculate",
        "file_path": str(path), "roles": ["general"], "verified": True,
    }])

    fn = registry.get_callable_skills_for_role("general")[0]
    import pytest
    with pytest.raises(RuntimeError, match="isolated skill execution"):
        fn()


def test_skill_path_cannot_escape_registered_skill_directories(tmp_path):
    runner = FakeSandbox()
    registry = make_registry(tmp_path, runner)
    outside = tmp_path / "outside.py"
    outside.write_text("def calculate():\n    return 7\n", encoding="utf-8")
    assert registry._load_callable_from_file(outside, "calculate") is None
    assert runner.calls == []


def test_stage_skill_records_content_digest_and_only_after_sandbox_passes(tmp_path):
    runner = FakeSandbox()
    registry = make_registry(tmp_path, runner)
    result = registry.stage_skill(
        "example", "calculate", "def calculate():\n    return 7",
    )
    assert result["ok"] is True
    staged = result["staged_skill"]
    import hashlib
    content = (registry.sandbox_dir / "example.py").read_bytes()
    assert staged["sha256"] == hashlib.sha256(content).hexdigest()


def test_stage_skill_does_not_register_when_sandbox_is_unavailable(tmp_path):
    runner = FakeSandbox({"status": "unavailable", "error": "bwrap_not_installed"})
    registry = make_registry(tmp_path, runner)
    result = registry.stage_skill(
        "example", "calculate", "def calculate():\n    return 7",
    )
    assert result["ok"] is False
    assert result["status"] == "sandbox_failed"
    assert registry.list_staged_skills() == []


def test_legacy_register_api_only_stages_and_never_activates(tmp_path):
    runner = FakeSandbox()
    registry = make_registry(tmp_path, runner)
    result = registry.register_skill(
        "example", "calculate", "def calculate():\n    return 7",
    )
    assert result["ok"] is True
    assert result["status"] == "staged_for_review"
    assert registry.list_skills() == []


def test_sandbox_unavailability_never_passes_an_expected_failure_case(tmp_path):
    runner = FakeSandbox({"status": "unavailable", "error": "bwrap_not_installed"})
    registry = make_registry(tmp_path, runner)
    result = registry.stage_skill(
        "expected_failure", "calculate", "def calculate():\n    return 7",
        test_cases=[{"name": "expected-error", "args": {}, "expect_ok": False}],
    )
    assert result["ok"] is False
    assert result["status"] == "sandbox_failed"
    assert registry.list_staged_skills() == []


def test_sandbox_skill_proxy_preserves_model_tool_signature(tmp_path):
    import inspect

    runner = FakeSandbox()
    registry = make_registry(tmp_path, runner)
    path = registry.skills_dir / "typed_skill.py"
    path.write_text(
        "def calculate(amount: int, label: str = 'ok'):\n    return amount\n",
        encoding="utf-8",
    )
    proxy = registry._load_callable_from_file(path, "calculate")
    assert proxy is not None
    signature = inspect.signature(proxy)
    assert signature.parameters["amount"].annotation is int
    assert signature.parameters["amount"].default is inspect.Parameter.empty
    assert signature.parameters["label"].annotation is str
    assert signature.parameters["label"].default == "ok"


def test_sandbox_skill_proxy_rejects_variadic_signatures(tmp_path):
    runner = FakeSandbox()
    registry = make_registry(tmp_path, runner)
    path = registry.skills_dir / "variadic.py"
    path.write_text("def calculate(*args):\n    return 1\n", encoding="utf-8")
    assert registry._load_callable_from_file(path, "calculate") is None


def test_skill_promotion_request_uses_durable_store_and_is_deduplicated(tmp_path):
    runner = FakeSandbox()
    registry = make_registry(tmp_path, runner)
    assert registry.stage_skill("example", "calculate", "def calculate():\n    return 7")["ok"]
    first = registry.request_staged_skill_approval("example", actor_role="coder")
    second = registry.request_staged_skill_approval("example", actor_role="coder")
    assert first["ok"] is True
    assert first["status"] == "pending"
    assert second["request_id"] == first["request_id"]
    assert registry.list_skill_approval_requests(status="pending")[0]["request_id"] == first["request_id"]
    assert registry.decide_skill_approval(first["request_id"], decision="approve")["status"] == "identity_provider_unavailable"


def test_legacy_approval_flag_cannot_bypass_durable_skill_approval(tmp_path):
    runner = FakeSandbox()
    registry = make_registry(tmp_path, runner)
    assert registry.stage_skill("example", "calculate", "def calculate():\n    return 7")["ok"]
    result = registry.promote_staged_skill(
        "example", actor_role="coder", require_human_approval=False,
    )
    assert result["status"] == "pending"
    assert registry.list_skills() == []


def test_approved_unchanged_skill_promotes_once_through_durable_approval(tmp_path):
    from approval_service import AuthenticatedApprovalService
    from approval_store import ApprovalStore

    runner = FakeSandbox()
    store = ApprovalStore(str(tmp_path / "state" / "approvals.sqlite3"))
    service = AuthenticatedApprovalService(
        store,
        principal_provider=lambda: {
            "authenticated": True, "subject": "human-admin", "role": "admin",
        },
    )
    registry = make_registry(tmp_path, runner, approval_service=service)
    assert registry.stage_skill("example", "calculate", "def calculate():\n    return 7")["ok"]
    request = registry.request_staged_skill_approval("example", actor_role="coder")
    assert registry.decide_skill_approval(request["request_id"], decision="approve")["status"] == "approved"
    promoted = registry.promote_staged_skill(
        "example", actor_role="coder", approval_request_id=request["request_id"],
    )
    assert promoted["ok"] is True
    assert [item["name"] for item in registry.list_skills()] == ["example"]
    assert store.get_request(request["request_id"])["status"] == "consumed"


def test_changed_skill_content_cannot_consume_durable_approval(tmp_path):
    from approval_service import AuthenticatedApprovalService
    from approval_store import ApprovalStore

    runner = FakeSandbox()
    store = ApprovalStore(str(tmp_path / "state" / "approvals.sqlite3"))
    service = AuthenticatedApprovalService(
        store,
        principal_provider=lambda: {
            "authenticated": True, "subject": "human-admin", "role": "admin",
        },
    )
    registry = make_registry(tmp_path, runner, approval_service=service)
    assert registry.stage_skill("example", "calculate", "def calculate():\n    return 7")["ok"]
    request = registry.request_staged_skill_approval("example", actor_role="coder")
    assert registry.decide_skill_approval(request["request_id"], decision="approve")["status"] == "approved"
    (registry.sandbox_dir / "example.py").write_text(
        "def calculate():\n    return 99\n", encoding="utf-8",
    )
    result = registry.promote_staged_skill(
        "example", actor_role="coder", approval_request_id=request["request_id"],
    )
    assert result["status"] == "content_changed"
    assert store.get_request(request["request_id"])["status"] == "approved"
    assert registry.list_skills() == []
