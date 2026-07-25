"""no_proxy helper + proxy infra fail-fast."""

from __future__ import annotations

import os
import unittest
import urllib.request

from server.market.failover import _is_infra_proxy_fail
from server.market.no_proxy import without_system_proxy


class TestNoProxy(unittest.TestCase):
    def test_without_system_proxy_empties_getproxies(self) -> None:
        import requests.utils as req_utils

        os.environ["HTTP_PROXY"] = "http://127.0.0.1:9"
        try:
            with without_system_proxy():
                self.assertEqual(urllib.request.getproxies(), {})
                self.assertEqual(req_utils.getproxies(), {})
                self.assertNotIn("HTTP_PROXY", os.environ)
            self.assertEqual(os.environ.get("HTTP_PROXY"), "http://127.0.0.1:9")
        finally:
            os.environ.pop("HTTP_PROXY", None)

    def test_infra_proxy_detect(self) -> None:
        self.assertTrue(
            _is_infra_proxy_fail(
                "ProxyError: Unable to connect to proxy RemoteDisconnected"
            )
        )
        self.assertFalse(_is_infra_proxy_fail("TimeoutError: timed out"))


if __name__ == "__main__":
    unittest.main()
