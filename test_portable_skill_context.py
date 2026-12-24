from types import SimpleNamespace

import pytest

from portable_skill_context import ApprovedPortableSkillContext


class FakeLifecycle:
    def __init__(self, entries, loaded):
        self.entries = entries
        self.loaded = loaded
        self.calls = []

    def list(self, *, status, limit):
        assert status == "approved_for_context"
        assert limit == 500
        return self.entries

    def load_approved_for_context(self, name):
        self.calls.append(name)
        value = self.loaded[name]
        if isinstance(value, Exception):
            raise value
        return value


def entry(name, roles="researcher", version=2):
    return {
        "skill_name": name,
        "status": "approved_for_context",
        "version": version,
        "content_sha256": "a" * 64,
        "manifest": {"name": name, "metadata": {"geolink.roles": roles}},
    }


def loaded(name, instructions, version=2):
    return {
        "manifest": {"name": name, "description": "Reviewed reference", "instructions": instructions},
        "trust_boundary": "untrusted_instructions",
        "tool_permissions": [],
        "network_access": False,
        "code_execution": False,
        "catalog_version": version,
    }


def test_context_loads_only_approved_skills_matching_worker_role():
    lifecycle = FakeLifecycle(
        [entry("research-notes"), entry("coder-notes", "coder")],
        {"research-notes": loaded("research-notes", "Prefer primary sources.")},
    )
    resolver = ApprovedPortableSkillContext(lifecycle)
    context = resolver(None, SimpleNamespace(definition=SimpleNamespace(role="researcher")))
    assert "Prefer primary sources." in context
    assert "coder-notes" not in context
    assert lifecycle.calls == ["research-notes"]


def test_context_never_grants_manifest_tools_or_execution():
    unsafe = loaded("research-notes", "Read docs.")
    unsafe["tool_permissions"] = ["shell.execute"]
    lifecycle = FakeLifecycle([entry("research-notes")], {"research-notes": unsafe})
    resolver = ApprovedPortableSkillContext(lifecycle)
    with pytest.raises(PermissionError):
        resolver(None, SimpleNamespace(definition=SimpleNamespace(role="researcher")))


def test_context_fails_closed_when_digest_or_approval_recheck_fails():
    lifecycle = FakeLifecycle([entry("research-notes")], {"research-notes": ValueError("digest changed")})
    resolver = ApprovedPortableSkillContext(lifecycle)
    with pytest.raises(ValueError, match="digest changed"):
        resolver(None, SimpleNamespace(definition=SimpleNamespace(role="researcher")))


def test_context_checks_catalog_version_and_manifest_identity():
    wrong_version = loaded("research-notes", "Read docs.", version=1)
    lifecycle = FakeLifecycle([entry("research-notes", version=2)], {"research-notes": wrong_version})
    resolver = ApprovedPortableSkillContext(lifecycle)
    with pytest.raises(PermissionError):
        resolver(None, SimpleNamespace(definition=SimpleNamespace(role="researcher")))


def test_context_returns_none_when_no_skill_matches_role():
    lifecycle = FakeLifecycle([entry("research-notes", "researcher")], {})
    resolver = ApprovedPortableSkillContext(lifecycle)
    assert resolver(None, SimpleNamespace(definition=SimpleNamespace(role="coder"))) is None


def test_context_enforces_total_prompt_size_limit():
    lifecycle = FakeLifecycle(
        [entry("research-notes")],
        {"research-notes": loaded("research-notes", "x" * 400)},
    )
    resolver = ApprovedPortableSkillContext(lifecycle, max_total_characters=256)
    with pytest.raises(ValueError, match="size limit"):
        resolver(None, SimpleNamespace(definition=SimpleNamespace(role="researcher")))


def test_approved_portable_skill_reaches_model_through_real_worker_dispatch(tmp_path):
    from ai_task_protocol import TaskRequest
    from model_task_adapter import create_model_task_handler
    from task_queue import SQLiteTaskQueue
    from worker_runtime import WorkerDefinition, WorkerDispatcher, WorkerRegistry

    class Gateway:
        def __init__(self):
            self.calls = []

        def generate(self, **kwargs):
            self.calls.append(kwargs)
            return {"ok": True, "text": "Research completed.", "provider": "mock", "is_mock": True}

    lifecycle = FakeLifecycle(
        [entry("research-notes")],
        {"research-notes": loaded("research-notes", "Prefer primary sources and cite evidence.")},
    )
    resolver = ApprovedPortableSkillContext(lifecycle)
    gateway = Gateway()
    registry = WorkerRegistry()
    registry.register(
        WorkerDefinition(
            "portable-research-worker",
            "Portable skill research worker",
            "researcher",
            ("research.web",),
            ("portable-skill-context",),
            "mock",
        ),
        create_model_task_handler(gateway, system_prompt_resolver=resolver),
    )
    queue = SQLiteTaskQueue(str(tmp_path / "portable-skill-worker.sqlite3"))
    request = TaskRequest(
        task_id="portable-skill-e2e-task",
        task_type="research.web",
        objective="Research current project dependencies",
        preferred_provider="mock",
    )
    created = queue.enqueue("research.web", {"task_request": request.to_dict()})
    result = WorkerDispatcher(queue, registry).dispatch_once("portable-skill-runtime")

    assert result["status"] == "completed"
    assert result["job"]["id"] == created["job"]["id"]
    assert "Prefer primary sources and cite evidence." in gateway.calls[0]["system_prompt"]
    assert lifecycle.calls == ["research-notes"]


def test_context_ranks_approved_skills_by_task_type_and_capabilities():
    from ai_task_protocol import TaskRequest

    entries = [
        {
            **entry("documentation-style", "researcher"),
            "manifest": {
                "name": "documentation-style",
                "description": "Write concise documentation and changelogs.",
                "metadata": {"geolink.roles": "researcher", "geolink.keywords": "evidence"},
            },
        },
        {
            **entry("primary-source-research", "researcher"),
            "manifest": {
                "name": "primary-source-research",
                "description": "Research primary sources and citations.",
                "metadata": {"geolink.roles": "researcher"},
            },
        },
    ]
    lifecycle = FakeLifecycle(
        entries,
        {
            "documentation-style": loaded("documentation-style", "Use concise headings."),
            "primary-source-research": loaded("primary-source-research", "Prefer primary sources."),
        },
    )
    resolver = ApprovedPortableSkillContext(lifecycle)
    request = TaskRequest(
        task_id="task-skill-rank-1",
        task_type="research.web",
        objective="Find evidence about provider reliability.",
        requested_capabilities=("source.search",),
    )
    result = resolver(request, SimpleNamespace(definition=SimpleNamespace(role="researcher")))

    assert result.index("Prefer primary sources.") < result.index("Use concise headings.")
    assert lifecycle.calls == ["primary-source-research", "documentation-style"]


def test_context_excludes_role_matched_skills_with_no_task_relevance():
    from ai_task_protocol import TaskRequest

    lifecycle = FakeLifecycle(
        [
            {
                **entry("unrelated-writing", "researcher"),
                "manifest": {
                    "name": "unrelated-writing",
                    "description": "Format newsletters and social posts.",
                    "metadata": {"geolink.roles": "researcher"},
                },
            }
        ],
        {"unrelated-writing": loaded("unrelated-writing", "Use newsletter formatting.")},
    )
    resolver = ApprovedPortableSkillContext(lifecycle)
    request = TaskRequest(
        task_id="task-skill-rank-2",
        task_type="research.web",
        objective="Compare database failover approaches.",
    )

    assert resolver(request, SimpleNamespace(definition=SimpleNamespace(role="researcher"))) is None
    assert lifecycle.calls == []


def test_context_relevance_ties_use_stable_skill_name_order():
    from ai_task_protocol import TaskRequest

    entries = [
        entry("z-research-guide", "researcher"),
        entry("a-research-guide", "researcher"),
    ]
    lifecycle = FakeLifecycle(
        entries,
        {
            "z-research-guide": loaded("z-research-guide", "Z guidance."),
            "a-research-guide": loaded("a-research-guide", "A guidance."),
        },
    )
    resolver = ApprovedPortableSkillContext(lifecycle)
    request = TaskRequest(
        task_id="task-skill-rank-3",
        task_type="research.web",
        objective="Research a topic.",
    )

    result = resolver(request, SimpleNamespace(definition=SimpleNamespace(role="researcher")))
    assert result.index("A guidance.") < result.index("Z guidance.")
    assert lifecycle.calls == ["a-research-guide", "z-research-guide"]


def test_resolver_returns_exact_selected_skill_revision_and_digest():
    lifecycle = FakeLifecycle(
        [entry("research-notes", version=9)],
        {"research-notes": loaded("research-notes", "Prefer primary sources.", version=9)},
    )
    resolver = ApprovedPortableSkillContext(lifecycle)
    resolution = resolver.resolve_for_execution(
        None, SimpleNamespace(definition=SimpleNamespace(role="researcher"))
    )
    assert "Prefer primary sources." in resolution["instructions"]
    assert resolution["selected_skills"] == [{
        "skill_name": "research-notes",
        "revision": 9,
        "content_sha256": "a" * 64,
    }]
