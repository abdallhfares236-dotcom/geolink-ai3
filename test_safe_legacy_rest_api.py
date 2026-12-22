import socket

import tools


class FakeResponse:
    def __init__(self, status=200, body=b'{"items":[1,2]}'):
        self.status = status
        self._body = body

    def read(self, limit):
        return self._body[:limit]


class FakePinnedConnection:
    instances = []

    def __init__(self, host, port, pinned_ip, timeout):
        self.host = host
        self.port = port
        self.pinned_ip = pinned_ip
        self.timeout = timeout
        self.request_data = None
        self.closed = False
        self.response = FakeResponse()
        self.instances.append(self)

    def request(self, method, target, headers):
        self.request_data = (method, target, dict(headers))

    def getresponse(self):
        return self.response

    def close(self):
        self.closed = True


def public_dns(host, port, type=socket.SOCK_STREAM):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


def configure(monkeypatch, *, dns=public_dns):
    monkeypatch.setenv("GEOLINK_ALLOWED_API_HOSTS", "api.example.com")
    monkeypatch.setattr(tools.socket, "getaddrinfo", dns)
    monkeypatch.setattr(tools, "_PinnedHTTPSConnection", FakePinnedConnection)
    FakePinnedConnection.instances.clear()


def test_legacy_rest_tool_pins_dns_and_performs_only_safe_get(monkeypatch):
    configure(monkeypatch)
    result = tools.call_rest_api("https://api.example.com/v1/items?limit=10")

    assert result == {"ok": True, "status_code": 200, "data": {"items": [1, 2]}}
    connection = FakePinnedConnection.instances[0]
    assert connection.pinned_ip == "93.184.216.34"
    assert connection.host == "api.example.com"
    assert connection.request_data[0] == "GET"
    assert connection.request_data[1] == "/v1/items?limit=10"
    assert connection.closed is True


def test_legacy_rest_tool_rejects_mutations_payload_and_credentials(monkeypatch):
    configure(monkeypatch)
    assert tools.call_rest_api("https://api.example.com/items", method="POST")["ok"] is False
    assert tools.call_rest_api("https://api.example.com/items", payload={"x": 1})["ok"] is False
    assert tools.call_rest_api(
        "https://api.example.com/items", headers={"Authorization": "Bearer secret"}
    )["ok"] is False
    assert tools.call_rest_api("https://api.example.com/items?api_key=secret")["ok"] is False
    assert FakePinnedConnection.instances == []


def test_legacy_rest_tool_rejects_unallowlisted_host_and_private_dns(monkeypatch):
    configure(monkeypatch)
    assert tools.call_rest_api("https://other.example.com/items")["ok"] is False

    def private_dns(host, port, type=socket.SOCK_STREAM):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.5", port))]

    configure(monkeypatch, dns=private_dns)
    assert tools.call_rest_api("https://api.example.com/items")["ok"] is False
    assert FakePinnedConnection.instances == []


def test_legacy_rest_tool_rejects_redirects_and_oversized_responses(monkeypatch):
    configure(monkeypatch)
    monkeypatch.setattr(FakePinnedConnection, "getresponse", lambda self: FakeResponse(302, b""))
    redirect = tools.call_rest_api("https://api.example.com/items")
    assert redirect["ok"] is False
    assert "إعادة توجيه" in redirect["error"]

    configure(monkeypatch)
    monkeypatch.setattr(FakePinnedConnection, "getresponse", lambda self: FakeResponse(200, b"x" * 1_048_577))
    oversized = tools.call_rest_api("https://api.example.com/items")
    assert oversized["ok"] is False
    assert oversized["ok"] is False


def test_legacy_rest_tool_rejects_non_https_credentials_and_path_traversal(monkeypatch):
    configure(monkeypatch)
    assert tools.call_rest_api("http://api.example.com/items")["ok"] is False
    assert tools.call_rest_api("https://user:pass@api.example.com/items")["ok"] is False
    assert tools.call_rest_api("https://api.example.com/a/../admin")["ok"] is False
    assert tools.call_rest_api("https://api.example.com/a/%2e%2e/admin")["ok"] is False
    assert tools.call_rest_api("https://api.example.com/a/%252e%252e/admin")["ok"] is False
    assert tools.call_rest_api("https://api.example.com/items?auth=secret")["ok"] is False
    assert FakePinnedConnection.instances == []
