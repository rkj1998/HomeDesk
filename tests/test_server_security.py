"""Unit tests for HomeDesk auth rate limiting, ICE config, and DuckDNS updater."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import duckdns_update
import server


class _FakeClock:
    def __init__(self, start: float = 100.0) -> None:
        self.now = start

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._buf = io.BytesIO(body)

    def read(self) -> bytes:
        return self._buf.read()

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *_args: object) -> None:
        return None


class TestAuthRateLimiter(unittest.TestCase):
    def test_under_limit_and_lockout_on_fifth_failure(self) -> None:
        clock = _FakeClock()
        limiter = server.AuthRateLimiter(
            max_failures=5,
            window_seconds=300,
            lockout_seconds=900,
            clock=clock,
        )
        ip = "203.0.113.10"

        for _ in range(4):
            locked, retry_after = limiter.record_failure(ip)
            self.assertFalse(locked)
            self.assertEqual(retry_after, 0)
            is_locked, _ = limiter.is_locked(ip)
            self.assertFalse(is_locked)

        locked, retry_after = limiter.record_failure(ip)
        self.assertTrue(locked)
        self.assertGreater(retry_after, 0)
        self.assertEqual(retry_after, 900)

        is_locked, retry_after = limiter.is_locked(ip)
        self.assertTrue(is_locked)
        self.assertEqual(retry_after, 900)

        # Other IPs are unaffected
        other_locked, _ = limiter.is_locked("198.51.100.5")
        self.assertFalse(other_locked)

    def test_reset_on_success(self) -> None:
        clock = _FakeClock()
        limiter = server.AuthRateLimiter(
            max_failures=5,
            window_seconds=300,
            lockout_seconds=900,
            clock=clock,
        )
        ip = "203.0.113.20"

        for _ in range(4):
            limiter.record_failure(ip)
        limiter.record_success(ip)

        locked, retry_after = limiter.record_failure(ip)
        self.assertFalse(locked)
        self.assertEqual(retry_after, 0)

    def test_expiry_after_lockout_window(self) -> None:
        clock = _FakeClock()
        limiter = server.AuthRateLimiter(
            max_failures=5,
            window_seconds=300,
            lockout_seconds=900,
            clock=clock,
        )
        ip = "203.0.113.30"

        for _ in range(5):
            limiter.record_failure(ip)
        self.assertTrue(limiter.is_locked(ip)[0])

        clock.advance(899)
        locked, retry_after = limiter.is_locked(ip)
        self.assertTrue(locked)
        self.assertEqual(retry_after, 1)

        clock.advance(2)
        locked, retry_after = limiter.is_locked(ip)
        self.assertFalse(locked)
        self.assertEqual(retry_after, 0)


class TestBuildRtcConfiguration(unittest.TestCase):
    def test_default_stun_servers(self) -> None:
        rtc_config, json_servers = server.build_rtc_configuration({})
        self.assertEqual(len(json_servers), 1)
        self.assertEqual(
            json_servers[0]["urls"],
            [
                "stun:stun.l.google.com:19302",
                "stun:stun.cloudflare.com:3478",
            ],
        )
        self.assertEqual(len(rtc_config.iceServers), 1)
        self.assertEqual(rtc_config.iceServers[0].urls, json_servers[0]["urls"])

    def test_custom_stun_and_turn(self) -> None:
        cfg = {
            "ice_servers": [
                {"urls": "stun:stun.example.com:3478"},
                {
                    "urls": ["turn:turn.example.com:3478", "turns:turn.example.com:5349"],
                    "username": "homedesk",
                    "credential": "secret-value",
                },
            ]
        }
        rtc_config, json_servers = server.build_rtc_configuration(cfg)
        self.assertEqual(len(json_servers), 2)
        self.assertEqual(json_servers[0], {"urls": "stun:stun.example.com:3478"})
        self.assertEqual(json_servers[1]["username"], "homedesk")
        self.assertEqual(json_servers[1]["credential"], "secret-value")
        self.assertEqual(len(rtc_config.iceServers), 2)
        self.assertEqual(rtc_config.iceServers[1].username, "homedesk")
        self.assertEqual(rtc_config.iceServers[1].credential, "secret-value")

    def test_explicit_empty_list(self) -> None:
        rtc_config, json_servers = server.build_rtc_configuration({"ice_servers": []})
        self.assertEqual(json_servers, [])
        self.assertEqual(rtc_config.iceServers, [])


class TestDuckDnsUpdate(unittest.TestCase):
    def test_normalize_duckdns_domain(self) -> None:
        self.assertEqual(duckdns_update.normalize_duckdns_domain("myhome"), "myhome")
        self.assertEqual(duckdns_update.normalize_duckdns_domain("  MyHome.duckdns.org. "), "myhome")
        self.assertEqual(duckdns_update.normalize_duckdns_domain("test.DUCKDNS.ORG"), "test")

    def test_update_duckdns_ok(self) -> None:
        captured_urls: list[str] = []

        def fake_opener(url: str, timeout: float = 15) -> _FakeResponse:
            captured_urls.append(url)
            return _FakeResponse(b"OK")

        token = "super-secret-token-123"
        ok, message = duckdns_update.update_duckdns("myhome.duckdns.org", token, opener=fake_opener)
        self.assertTrue(ok)
        self.assertIn("myhome.duckdns.org", message)
        self.assertNotIn(token, message)
        self.assertEqual(len(captured_urls), 1)
        self.assertIn("domains=myhome", captured_urls[0])
        self.assertIn(f"token={token}", captured_urls[0])
        self.assertIn("ip=", captured_urls[0])

    def test_update_duckdns_ko_and_error_redacts_token(self) -> None:
        token = "super-secret-token-456"

        ok, message = duckdns_update.update_duckdns(
            "myhome",
            token,
            opener=lambda _url, timeout=15: _FakeResponse(b"KO"),
        )
        self.assertFalse(ok)
        self.assertNotIn(token, message)

        def failing_opener(url: str, timeout: float = 15) -> _FakeResponse:
            raise OSError(f"Network error for {url}")

        ok, message = duckdns_update.update_duckdns("myhome", token, opener=failing_opener)
        self.assertFalse(ok)
        self.assertNotIn(token, message)
        self.assertIn("***", message)


if __name__ == "__main__":
    unittest.main()
