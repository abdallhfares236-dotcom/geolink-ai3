import pytest

from safe_api_executor import (
    ApiExecutionDenied, ApiExecutionError, ApprovedApiOperation, SafeApiExecutor,
)


def operation(**changes):
    values = dict(
        operation_id="inventory.lookup",
        base_url="https://api.example.com/v1",
        method="GET",
        path_template="/items/{item_id}",
        allowed_hosts=("api.example.com",),
        path_parameters=("item_id",),
        query_parameters=("limit",),
        header_parameters=("if-match",),
        requires_approval=False,
        idempotent=True,
    )
    values.update(changes)
    return ApprovedApiOperation(**values)


def make_executor(**changes):
    captured = {}
    def transport(**kwargs):
        captured.update(kwargs)
        return {"status": 200, "body": b'{"items":[1,2]}'}
    options = {
        "credential_resolver": lambda ref: "Bearer test-secret",
        "authorization_check": lambda op, role, actor: True,
        "approval_verifier": lambda op_id, args, approval_id, actor: True,
        "dns_resolver": lambda host, port: ("93.184.216.34",),
        "transport": transport,
        "require_governed_context": False,
    }
    options.update(changes)
    return SafeApiExecutor(**options), captured


def test_safe_api_executor_builds_allowlisted_request_and_pins_public_dns():
    executor, captured = make_executor()
    result = executor.execute(operation(), {
        "path_item_id": "a b?",
        "query_limit": 10,
        "header_if-match": '"v1"',
    }, actor_role="researcher", actor_id="trusted-actor")
    assert result == {"ok": True, "status": "completed", "http_status": 200,
                      "result": {"items": [1, 2]}}
    assert captured["url"] == "https://api.example.com/v1/items/a%20b%3F?limit=10"
    assert captured["addresses"] == ("93.184.216.34",)
    assert captured["headers"]["If-Match"] == '"v1"'


def test_executor_rejects_private_or_mixed_dns_answers():
    executor, _ = make_executor(dns_resolver=lambda host, port: ("93.184.216.34", "127.0.0.1"))
    with pytest.raises(ApiExecutionDenied, match="non-public"):
        executor.execute(operation(), {"path_item_id": "1"}, actor_role="researcher", actor_id="actor")


def test_executor_requires_exact_host_allowlist_and_https():
    executor, _ = make_executor()
    with pytest.raises(ApiExecutionDenied, match="allowlist"):
        executor.execute(operation(allowed_hosts=("other.example.com",)), {"path_item_id": "1"},
                         actor_role="researcher", actor_id="actor")
    with pytest.raises(ApiExecutionDenied, match="HTTPS"):
        executor.execute(operation(base_url="http://api.example.com"), {"path_item_id": "1"},
                         actor_role="researcher", actor_id="actor")


def test_executor_requires_server_side_authorization_and_durable_approval():
    executor, _ = make_executor(authorization_check=lambda *args: False)
    with pytest.raises(ApiExecutionDenied, match="authorization"):
        executor.execute(operation(), {"path_item_id": "1"}, actor_role="researcher", actor_id="actor")
    executor, _ = make_executor()
    mutating = operation(method="POST", requires_approval=True, body_allowed=True,
                         path_template="/items", path_parameters=(), query_parameters=(),
                         header_parameters=())
    with pytest.raises(ApiExecutionDenied, match="durable approval"):
        executor.execute(mutating, {"body": {"name": "x"}}, actor_role="coder", actor_id="actor")
    executor.approval_verifier = lambda *args: False
    with pytest.raises(ApiExecutionDenied, match="verification"):
        executor.execute(mutating, {"body": {"name": "x"}}, actor_role="coder",
                         actor_id="actor", approval_id="approval-1")


def test_executor_never_accepts_caller_supplied_credentials_or_unknown_arguments():
    executor, captured = make_executor()
    with pytest.raises(ApiExecutionDenied, match="undeclared"):
        executor.execute(operation(), {"path_item_id": "1", "header_authorization": "Bearer evil"},
                         actor_role="researcher", actor_id="actor")
    assert not captured


def test_executor_resolves_secret_only_from_server_side_reference():
    captured = {}
    executor = SafeApiExecutor(
        credential_resolver=lambda ref: "Bearer from-secret-store",
        authorization_check=lambda *args: True,
        approval_verifier=lambda *args: True,
        dns_resolver=lambda host, port: ("93.184.216.34",),
        transport=lambda **kwargs: (captured.update(kwargs) or {"status": 200, "body": b'{}'}),
        require_governed_context=False,
    )
    op = operation(secret_ref="vault/team/api", credential_header="Authorization")
    executor.execute(op, {"path_item_id": "1"}, actor_role="researcher", actor_id="actor")
    assert captured["headers"]["Authorization"] == "Bearer from-secret-store"


def test_executor_rejects_redirects_and_oversized_responses():
    executor, _ = make_executor(transport=lambda **kwargs: {"status": 302, "body": b""})
    with pytest.raises(ApiExecutionDenied, match="redirects"):
        executor.execute(operation(), {"path_item_id": "1"}, actor_role="researcher", actor_id="actor")
    executor, _ = make_executor(transport=lambda **kwargs: {"status": 200, "body": b"x" * 2048},
                               max_response_bytes=1024)
    with pytest.raises(ApiExecutionError):
        executor.execute(operation(), {"path_item_id": "1"}, actor_role="researcher", actor_id="actor")


def test_executor_rejects_dot_segments_and_header_injection():
    executor, captured = make_executor()
    with pytest.raises(ApiExecutionDenied, match="traversal"):
        executor.execute(operation(path_template="/items/../{item_id}"), {"path_item_id": "1"},
                         actor_role="researcher", actor_id="actor")
    with pytest.raises(ApiExecutionDenied, match="header value"):
        executor.execute(operation(), {"path_item_id": "1", "header_if-match": "ok\r\nX-Evil: yes"},
                         actor_role="researcher", actor_id="actor")
    assert not captured


def test_executor_requires_approval_for_every_mutating_method_and_rejects_ip_hosts():
    executor, _ = make_executor()
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        with pytest.raises(ApiExecutionDenied, match="must require durable approval"):
            executor.execute(operation(method=method, requires_approval=False),
                {"path_item_id": "1"}, actor_role="coder", actor_id="actor")
    with pytest.raises(ApiExecutionDenied, match="DNS hostname"):
        executor.execute(operation(base_url="https://93.184.216.34/v1",
            allowed_hosts=("93.184.216.34",)), {"path_item_id": "1"},
            actor_role="researcher", actor_id="actor")


def test_executor_rejects_encoded_path_traversal_and_separator_injection():
    executor, captured = make_executor()
    with pytest.raises(ApiExecutionDenied, match="encoded"):
        executor.execute(operation(path_template="/items/%2e%2e/{item_id}"),
                         {"path_item_id": "x"}, actor_role="researcher", actor_id="actor")
    with pytest.raises(ApiExecutionDenied, match="path parameter"):
        executor.execute(operation(), {"path_item_id": "../admin"},
                         actor_role="researcher", actor_id="actor")
    with pytest.raises(ApiExecutionDenied, match="path parameter"):
        executor.execute(operation(), {"path_item_id": "%2e%2e%2fadmin"},
                         actor_role="researcher", actor_id="actor")
    assert not captured


def test_executor_rejects_non_boolean_body_policy():
    executor, captured = make_executor()
    with pytest.raises(ApiExecutionDenied, match="body policy"):
        executor.execute(operation(body_allowed="yes"), {"path_item_id": "x"},
                         actor_role="researcher", actor_id="actor")
    assert not captured


def test_executor_rejects_dot_segments_in_base_url_path():
    executor, captured = make_executor()
    with pytest.raises(ApiExecutionDenied, match="dot segments"):
        executor.execute(operation(base_url="https://api.example.com/v1/../private"),
                         {"path_item_id": "x"}, actor_role="researcher", actor_id="actor")
    assert not captured
