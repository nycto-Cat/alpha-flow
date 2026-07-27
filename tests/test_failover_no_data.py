"""Failover: empty window ≠ source failure."""

from __future__ import annotations

import unittest

from server.market.errors import NoDataError, NoDataEverywhere
from server.market.failover import SourceSpec, failover_status, reset_failover_state, run_chain


class TestFailoverNoData(unittest.TestCase):
    def setUp(self) -> None:
        reset_failover_state()

    def tearDown(self) -> None:
        reset_failover_state()

    def test_all_empty_raises_no_data_everywhere_without_fail_count(self) -> None:
        key = "test_kline_all_empty"

        def _empty(tag: str):
            def _run():
                raise NoDataError("empty", symbol="000755", window="2024-01-01:2024-01-31", source=tag)

            return _run

        with self.assertRaises(NoDataEverywhere) as ctx:
            run_chain(
                key,
                [
                    SourceSpec("em", "akshare.kline.em", 2.0, _empty("em")),
                    SourceSpec("sina", "akshare.kline.sina", 2.0, _empty("sina")),
                    SourceSpec("tx", "akshare.kline.tx", 2.0, _empty("tx")),
                ],
                per_source_cooldown=True,
                symbol="000755",
                window="2024-01-01:2024-01-31",
            )
        exc = ctx.exception
        self.assertEqual(exc.symbol, "000755")
        self.assertEqual(len(exc.no_data_sources), 3)
        st = failover_status(key)
        self.assertEqual(st["fail_count"], 0)
        for sid in ("em", "sina", "tx"):
            self.assertEqual(st["sources"].get(sid, {}).get("fail_count", 0), 0)
        self.assertNotIn("全部数据源失败", str(exc))

    def test_one_real_error_two_empty_reports_only_real(self) -> None:
        key = "test_kline_mixed"

        def _empty():
            raise NoDataError("empty", symbol="000001", window="w", source="em")

        def _boom():
            raise TimeoutError("upstream down")

        with self.assertRaises(RuntimeError) as ctx:
            run_chain(
                key,
                [
                    SourceSpec("em", "akshare.kline.em", 2.0, _empty),
                    SourceSpec("sina", "akshare.kline.sina", 2.0, _boom),
                    SourceSpec("tx", "akshare.kline.tx", 2.0, _empty),
                ],
                per_source_cooldown=True,
                symbol="000001",
                window="w",
            )
        msg = str(ctx.exception)
        self.assertIn("全部数据源失败", msg)
        self.assertIn("akshare.kline.sina", msg)
        self.assertIn("TimeoutError", msg)
        # empty sources must not appear in the failure detail
        self.assertNotIn("akshare.kline.em", msg)
        self.assertNotIn("akshare.kline.tx", msg)
        st = failover_status(key)
        self.assertEqual(st["sources"]["em"]["fail_count"], 0)
        self.assertEqual(st["sources"]["tx"]["fail_count"], 0)
        self.assertGreaterEqual(st["sources"]["sina"]["fail_count"], 1)

    def test_success_after_no_data_does_not_pollute(self) -> None:
        key = "test_kline_recover"
        calls = {"n": 0}

        def _em():
            raise NoDataError("empty", symbol="600519", window="w", source="em")

        def _sina():
            calls["n"] += 1
            return [{"date": "2024-01-02", "close": 1.0}]

        bars, tag = run_chain(
            key,
            [
                SourceSpec("em", "akshare.kline.em", 2.0, _em),
                SourceSpec("sina", "akshare.kline.sina", 2.0, _sina),
            ],
            per_source_cooldown=True,
            symbol="600519",
            window="w",
        )
        self.assertEqual(tag, "akshare.kline.sina")
        self.assertEqual(len(bars), 1)
        st = failover_status(key)
        self.assertEqual(st["sources"]["em"]["fail_count"], 0)


if __name__ == "__main__":
    unittest.main()
