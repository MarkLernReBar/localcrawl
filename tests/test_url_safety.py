"""Offline unit tests for the SSRF URL safety guard."""

from __future__ import annotations

import socket

import pytest

from localcrawl.core.url_safety import (
    SSRFBlockedError,
    is_safe_url,
    validate_url,
    validate_urls,
)


class TestBlockedTargets:
    @pytest.mark.parametrize(
        "url",
        [
            "http://127.0.0.1/",
            "http://127.0.0.1:8000/v1/scrape",
            "http://127.255.255.254/admin",
            "http://[::1]/",
            "http://[::1]:8080/health",
            "http://localhost/",
            "http://localhost:8000/",
            "http://localhost./",
            "http://api.localhost/v1",
            "http://localhost.localdomain/",
            "http://ip6-localhost/",
            "http://0.0.0.0/",
            "http://0.1.2.3/",
            "http://[::]/",
        ],
    )
    def test_blocks_loopback_and_unspecified(self, url: str) -> None:
        with pytest.raises(SSRFBlockedError):
            validate_url(url)
        assert not is_safe_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "http://10.0.0.1/",
            "http://10.255.255.254/internal",
            "http://172.16.0.1/",
            "http://172.24.10.5:9000/",
            "http://172.31.255.254/",
            "http://192.168.0.1/",
            "http://192.168.1.100/router",
            "http://[fc00::1]/",
            "http://[fd12:3456:789a::1]/",
            "http://100.64.0.1/",
            "http://100.100.100.200/latest/meta-data/",
        ],
    )
    def test_blocks_private_and_cgnat_networks(self, url: str) -> None:
        with pytest.raises(SSRFBlockedError):
            validate_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "http://169.254.169.254/latest/meta-data/",
            "http://169.254.169.254/latest/api/token",
            "http://169.254.170.2/v2/credentials",
            "http://[fe80::1]/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://metadata.google.internal./",
            "http://metadata.goog/",
            "http://instance-data.ec2.internal/",
            "http://service.corp.internal/secret",
            "http://printer.local/status",
            "http://nas.home.arpa/",
        ],
    )
    def test_blocks_metadata_link_local_and_internal_suffixes(self, url: str) -> None:
        with pytest.raises(SSRFBlockedError):
            validate_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "file:///etc/passwd",
            "ftp://example.com/archive.tar.gz",
            "gopher://127.0.0.1:6379/_INFO",
            "dict://127.0.0.1:11211/stat",
            "javascript:alert(1)",
            "data:text/html,<h1>hi</h1>",
            "",
            "   ",
            "example.com/no-scheme",
            "https://example.com/\r\nX-Injected: 1",
            "https://example.com/\x00null",
        ],
    )
    def test_blocks_disallowed_schemes_and_malformed_urls(self, url: str) -> None:
        with pytest.raises(SSRFBlockedError):
            validate_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "http://2130706433/",  # 127.0.0.1 as decimal int
            "http://2852039166/latest/meta-data/",  # 169.254.169.254 as decimal int
            "http://0x7f000001/",  # 127.0.0.1 in hex
            "http://0x7f.0.0.1/",  # mixed hex
            "http://0177.0.0.1/",  # octal 127.0.0.1
            "http://127.1/",  # shortened loopback
            "http://10.1/",  # shortened RFC1918
            "http://[::ffff:127.0.0.1]/",  # IPv4-mapped IPv6 loopback
            "http://[::ffff:169.254.169.254]/",  # IPv4-mapped IPv6 IMDS
            "http://[::ffff:10.0.0.1]/",  # IPv4-mapped IPv6 RFC1918
            "http://example.com@127.0.0.1/",  # userinfo credential smuggling
        ],
    )
    def test_blocks_obfuscated_ip_and_smuggling_bypasses(self, url: str) -> None:
        with pytest.raises(SSRFBlockedError):
            validate_url(url)


class TestAllowedPublicTargets:
    @pytest.mark.parametrize(
        "url",
        [
            "https://example.com",
            "https://example.com/docs/getting-started?lang=en",
            "http://docs.python.org/3/",
            "https://93.184.216.34/",
            "https://1.1.1.1/dns-query",
            "https://172.32.0.1/public",
            "https://192.169.1.1/public",
            "https://internal-docs.example.com/guide",
        ],
    )
    def test_allows_public_http_and_https_urls(self, url: str) -> None:
        assert validate_url(url) == url
        assert is_safe_url(url) is True

    def test_validate_urls_accepts_all_public_and_rejects_mixed(self) -> None:
        public = ["https://example.com/a", "https://example.org/b"]
        assert validate_urls(public) == public

        with pytest.raises(SSRFBlockedError) as exc_info:
            validate_urls(["https://example.com/a", "http://169.254.169.254/latest/meta-data/"])
        assert "169.254.169.254" in exc_info.value.url


class TestDNSResolutionGuard:
    def test_blocks_hostname_resolving_to_private_ip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fake_getaddrinfo(*_args, **_kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))]

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        with pytest.raises(SSRFBlockedError) as exc_info:
            validate_url("https://rebind.example.com/", resolve_dns=True)
        assert "127.0.0.1" in exc_info.value.reason

    def test_allows_hostname_resolving_to_public_ip(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fake_getaddrinfo(*_args, **_kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0))]

        monkeypatch.setattr(socket, "getaddrinfo", fake_getaddrinfo)
        assert validate_url("https://example.com/", resolve_dns=True) == "https://example.com/"
