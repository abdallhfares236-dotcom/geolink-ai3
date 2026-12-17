from github_self_evolver import GitHubSelfEvolver, _clean_branch


def test_self_evolver_defaults_to_recovery_branch(monkeypatch):
    monkeypatch.delenv("GITHUB_BRANCH", raising=False)
    evolver = GitHubSelfEvolver(token="test-token", repo="owner/repo")
    assert evolver.branch == "recovery/phase-0-1-baseline"
    assert evolver.is_configured is True


def test_self_evolver_refuses_main_branch(monkeypatch):
    monkeypatch.delenv("GITHUB_BRANCH", raising=False)
    evolver = GitHubSelfEvolver(token="test-token", repo="owner/repo", branch="main")
    assert evolver.branch == ""
    assert evolver.is_configured is False


def test_invalid_branch_fails_closed():
    assert _clean_branch("https://github.com/owner/repo") == ""
    assert _clean_branch("../main") == ""
