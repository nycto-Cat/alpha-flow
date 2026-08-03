"""Tests for WeChat browser session validity and login status helpers."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from server.publish import browser_publisher
from server.publish.wechat_login import (
    login_status_payload,
    pending_active,
    read_status_file,
    resolve_login_state,
)


def _session_payload(*, cookies: list[dict]) -> str:
    return json.dumps({"cookies": cookies}, ensure_ascii=False)


class SessionValidTests(unittest.TestCase):
    def test_analytics_cookies_only_invalid(self) -> None:
        future = time.time() + 7 * 86400
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wechat_session.json"
            path.write_text(
                _session_payload(
                    cookies=[
                        {"domain": ".qq.com", "expires": future, "name": "pgv_pvi"},
                        {"domain": ".qq.com", "expires": future, "name": "pgv_pvid"},
                    ]
                ),
                encoding="utf-8",
            )
            with patch.object(browser_publisher, "SESSION_PATH", path):
                self.assertFalse(browser_publisher.session_valid())

    def test_valid_auth_cookie_with_future_expiry(self) -> None:
        future = time.time() + 7 * 86400
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wechat_session.json"
            path.write_text(
                _session_payload(
                    cookies=[{"domain": ".qq.com", "expires": future, "name": "slave_sid"}]
                ),
                encoding="utf-8",
            )
            with patch.object(browser_publisher, "SESSION_PATH", path):
                self.assertTrue(browser_publisher.session_valid())

    def test_auth_cookie_session_type_counts_valid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wechat_session.json"
            path.write_text(
                _session_payload(
                    cookies=[{"domain": "mp.weixin.qq.com", "expires": -1, "name": "slave_sid"}]
                ),
                encoding="utf-8",
            )
            with patch.object(browser_publisher, "SESSION_PATH", path):
                self.assertTrue(browser_publisher.session_valid())

    def test_expired_auth_cookie_invalid(self) -> None:
        past = time.time() - 86400
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wechat_session.json"
            path.write_text(
                _session_payload(
                    cookies=[{"domain": ".qq.com", "expires": past, "name": "slave_sid"}]
                ),
                encoding="utf-8",
            )
            with patch.object(browser_publisher, "SESSION_PATH", path):
                self.assertFalse(browser_publisher.session_valid())

    def test_corrupt_session_file_invalid(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "wechat_session.json"
            path.write_text("not-json", encoding="utf-8")
            with patch.object(browser_publisher, "SESSION_PATH", path):
                self.assertFalse(browser_publisher.session_valid())


class WechatLoginStatusTests(unittest.TestCase):
    def test_pending_active_within_window(self) -> None:
        from datetime import datetime, timezone

        now = time.time()
        ts = datetime.fromtimestamp(now - 60, tz=timezone.utc).isoformat()
        with patch(
            "server.publish.wechat_login.read_status_file",
            return_value={"status": "pending", "ts": ts},
        ):
            self.assertTrue(pending_active(now=now))

    def test_pending_expired_resolves_timeout(self) -> None:
        from datetime import datetime, timezone

        now = time.time()
        ts = datetime.fromtimestamp(now - 400, tz=timezone.utc).isoformat()
        with patch(
            "server.publish.wechat_login.read_status_file",
            return_value={"status": "pending", "ts": ts},
        ):
            self.assertFalse(pending_active(now=now))
            self.assertEqual(resolve_login_state(now=now), "timeout")

    def test_login_status_includes_session_valid(self) -> None:
        with patch(
            "server.publish.wechat_login.read_status_file",
            return_value={"status": "success", "ts": None, "detail": ""},
        ), patch(
            "server.publish.wechat_login.resolve_login_state",
            return_value="success",
        ), patch(
            "server.publish.wechat_login.session_valid",
            return_value=True,
        ):
            payload = login_status_payload()
        self.assertEqual(payload["state"], "success")
        self.assertTrue(payload["session_valid"])


if __name__ == "__main__":
    unittest.main()
