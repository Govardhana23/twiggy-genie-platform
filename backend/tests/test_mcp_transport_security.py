"""Unit tests for MCP transport-security configuration (public host allowlist)."""

from __future__ import annotations

from mcp.server.transport_security import TransportSecurityMiddleware

import mcp_server.server as mcp_server
from mcp_server.server import build_transport_security


def test_default_uses_sdk_localhost_protection(monkeypatch):
    monkeypatch.setattr(mcp_server.settings, "mcp_allowed_hosts", "")
    monkeypatch.setattr(mcp_server.settings, "mcp_allowed_origins", "")
    assert build_transport_security() is None
    # FastMCP then applies its own localhost-only Host/Origin allowlist.
    configured = mcp_server.mcp.settings.transport_security
    assert configured is not None
    assert configured.enable_dns_rebinding_protection is True
    assert "127.0.0.1:*" in configured.allowed_hosts
    assert "localhost:*" in configured.allowed_hosts
    # A foreign Host is rejected by default (the cause of HTTP 421 behind a tunnel).
    middleware = TransportSecurityMiddleware(configured)
    assert middleware._validate_host("127.0.0.1:8000") is True
    assert middleware._validate_host("genie.example.com") is False


def test_public_hosts_and_origins_extend_localhost(monkeypatch):
    monkeypatch.setattr(mcp_server.settings, "mcp_allowed_hosts", "genie.example.com, api.example.com:8443")
    monkeypatch.setattr(mcp_server.settings, "mcp_allowed_origins", "https://genie.example.com, https://app.example.com:8443")
    security = build_transport_security()
    assert security is not None
    assert security.enable_dns_rebinding_protection is True

    # localhost defaults stay allowed alongside the public values
    assert security.allowed_hosts == [
        "127.0.0.1:*",
        "localhost:*",
        "[::1]:*",
        "genie.example.com",
        "genie.example.com:*",
        "api.example.com:8443",
    ]
    assert security.allowed_origins == [
        "http://127.0.0.1:*",
        "http://localhost:*",
        "http://[::1]:*",
        "https://genie.example.com",
        "https://genie.example.com:*",
        "https://app.example.com:8443",
    ]

    middleware = TransportSecurityMiddleware(security)
    # bare hostname matches with or without a port
    assert middleware._validate_host("genie.example.com") is True
    assert middleware._validate_host("genie.example.com:443") is True
    # explicit port matches only that port
    assert middleware._validate_host("api.example.com:8443") is True
    assert middleware._validate_host("api.example.com") is False
    # localhost still works; unknown hosts are still rejected
    assert middleware._validate_host("127.0.0.1:8000") is True
    assert middleware._validate_host("evil.example.com") is False
    assert middleware._validate_host("genie.example.com.evil.test") is False
    # browser Origin validation
    assert middleware._validate_origin(None) is True
    assert middleware._validate_origin("https://genie.example.com") is True
    assert middleware._validate_origin("https://genie.example.com:443") is True
    assert middleware._validate_origin("https://app.example.com:8443") is True
    assert middleware._validate_origin("https://app.example.com") is False
    assert middleware._validate_origin("https://evil.example.com") is False


def test_origin_only_configuration_still_rejects_unknown_hosts(monkeypatch):
    monkeypatch.setattr(mcp_server.settings, "mcp_allowed_hosts", "")
    monkeypatch.setattr(mcp_server.settings, "mcp_allowed_origins", "https://genie.example.com")
    security = build_transport_security()
    assert security is not None
    assert security.allowed_hosts == ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    assert "https://genie.example.com" in security.allowed_origins


def test_render_external_hostname_is_allowed_automatically(monkeypatch):
    monkeypatch.setattr(mcp_server.settings, "mcp_allowed_hosts", "")
    monkeypatch.setattr(mcp_server.settings, "mcp_allowed_origins", "")
    monkeypatch.setattr(mcp_server.settings, "render_external_hostname", "twiggy-genie.onrender.com")
    security = build_transport_security()
    assert security is not None
    assert "twiggy-genie.onrender.com" in security.allowed_hosts
    assert "https://twiggy-genie.onrender.com" in security.allowed_origins
    middleware = TransportSecurityMiddleware(security)
    assert middleware._validate_host("twiggy-genie.onrender.com") is True
    assert middleware._validate_origin("https://twiggy-genie.onrender.com") is True
    assert middleware._validate_host("evil.onrender.com") is False
    assert middleware._validate_host("127.0.0.1:8000") is True
