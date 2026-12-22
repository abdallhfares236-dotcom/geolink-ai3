import socket

import tools


def test_rest_api_denies_all_hosts_when_allowlist_is_empty(monkeypatch):
    monkeypatch.delenv("GEOLINK_ALLOWED_API_HOSTS", raising=False)
    result = tools.call_rest_api("https://api.example.com/v1/status")
    assert result["ok"] is False
    assert "غير مصرح" in result["error"]


def test_rest_api_rejects_plain_http_even_if_host_is_allowlisted(monkeypatch):
    monkeypatch.setenv("GEOLINK_ALLOWED_API_HOSTS", "api.example.com")
    result = tools.call_rest_api("http://api.example.com/v1/status")
    assert result["ok"] is False
    assert "HTTPS" in result["error"]


def test_rest_api_rejects_hosts_not_in_exact_allowlist(monkeypatch):
    monkeypatch.setenv("GEOLINK_ALLOWED_API_HOSTS", "example.com")
    result = tools.call_rest_api("https://api.example.com/v1/status")
    assert result["ok"] is False
    assert "غير مصرح" in result["error"]


def test_rest_api_rejects_private_dns_answers_before_network(monkeypatch):
    monkeypatch.setenv("GEOLINK_ALLOWED_API_HOSTS", "api.example.com")
    monkeypatch.setattr(
        tools.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))
        ],
    )
    monkeypatch.setattr(
        tools,
        "_PinnedHTTPSConnection",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("network must not be opened for private DNS answers")
        ),
    )
    result = tools.call_rest_api("https://api.example.com/v1/status")
    assert result["ok"] is False
    assert "IP" in result["error"]


def test_rest_api_rejects_reserved_transport_headers(monkeypatch):
    monkeypatch.setenv("GEOLINK_ALLOWED_API_HOSTS", "api.example.com")
    monkeypatch.setattr(
        tools.socket,
        "getaddrinfo",
        lambda *args, **kwargs: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))
        ],
    )
    result = tools.call_rest_api(
        "https://api.example.com/v1/status",
        headers={"Host": "127.0.0.1"},
    )
    assert result["ok"] is False
    assert "غير مسموحة" in result["error"]
