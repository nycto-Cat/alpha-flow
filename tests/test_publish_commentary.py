"""Tests for daily commentary publish pipeline."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from server.publish import gzh_style, validate, wechat_mp
from server.publish.validate import AI_LABEL, DISCLAIMER


def _sample_facts() -> dict:
    return {
        "pub_date": "2026-07-29",
        "n_bullish": 4,
        "yesterday_hits": 3,
        "yesterday_hit_rate": 0.75,
        "yesterday_hit_rate_pct": "75.0%",
        "csi300_chg_pct": -0.42,
        "stocks": [
            {
                "symbol": "600519",
                "name": "贵州茅台",
                "industry": "白酒Ⅱ",
                "close": 1308.0,
                "chg_pct": -1.47,
                "score": 0.83,
                "capital_flow_main_pct": 2.1,
                "t1_hit_rate_20d": 0.58,
                "pred_date": "2026-07-29",
            }
        ],
    }


def _valid_md(facts: dict | None = None) -> str:
    facts = facts or _sample_facts()
    pub = str(facts.get("pub_date") or "2026-07-29")
    hr_pct = facts.get("yesterday_hit_rate_pct") or "75.0%"
    sym = (facts.get("stocks") or [{}])[0].get("symbol", "600519")
    body = (
        f"{AI_LABEL}\n\n"
        f"## 今日概览\n\n"
        f"{pub} 系统今日标记看多 {facts['n_bullish']} 只。"
        f"昨日预测命中 {facts['yesterday_hits']} 次，命中率 {hr_pct}。"
        f"沪深300涨跌幅 {facts.get('csi300_chg_pct', -0.42)}%。\n\n"
        f"## {sym} 贵州茅台\n\n"
        f"白酒Ⅱ行业，收盘价 1308.0，涨跌幅 -1.47%，composite 得分 0.83，"
        f"主力净流入占比 2.1%，近20日 T+1 命中率 58.0%。\n\n"
        f"## 风险与失效条件\n\n"
        f"若市场 regime 切换或流动性骤降，信号可能失效。本记录仅为实验日志。\n\n"
        f"{DISCLAIMER}\n"
    )
    # pad to meet length gate
    while len(body.replace("\n", "").replace(" ", "")) < 620:
        body += "系统记录仅呈现客观信号，不构成操作建议。\n"
    return body


class ValidateCommentaryTests(unittest.TestCase):
    def _number_errors(self, result: validate.ValidationResult) -> list[str]:
        return [e for e in result.errors if "数值未在事实块" in e]

    def test_date_zero_pad_no_false_positive(self) -> None:
        facts = _sample_facts()
        facts["pub_date"] = "2026-08-03"
        md = _valid_md(facts) + "\n另记日期形式 08月03日。"
        result = validate.validate_commentary(md, facts)
        self.assertEqual(self._number_errors(result), [])

    def test_hit_rate_one_as_percent_and_decimal(self) -> None:
        facts = _sample_facts()
        facts["yesterday_hit_rate"] = 1.0
        facts["yesterday_hit_rate_pct"] = "100.0%"
        md = _valid_md(facts).replace("100.0%", "100%")
        md = md.replace("命中率 100%", "命中率 1.0")
        result = validate.validate_commentary(md, facts)
        self.assertEqual(self._number_errors(result), [])

    def test_yesterday_reviewed_allowed_via_recursive_walk(self) -> None:
        facts = _sample_facts()
        facts["yesterday_reviewed"] = 38
        md = _valid_md(facts) + "\n昨日共审查 38只标的。"
        result = validate.validate_commentary(md, facts)
        self.assertEqual(self._number_errors(result), [])

    def test_time_not_counted_as_number(self) -> None:
        md = _valid_md() + "\n数据截至 16:38 收盘。"
        result = validate.validate_commentary(md, _sample_facts())
        self.assertFalse(any("数值未在事实块中：38" in e for e in self._number_errors(result)))
        self.assertFalse(any("数值未在事实块中：16" in e for e in self._number_errors(result)))

    def test_index_noun_not_counted_as_number(self) -> None:
        md = _valid_md().replace("沪深300涨跌幅", "沪深300 收跌")
        result = validate.validate_commentary(md, _sample_facts())
        self.assertFalse(any("数值未在事实块中：300" in e for e in self._number_errors(result)))

    def test_hallucinated_turnover_still_blocked_with_context(self) -> None:
        md = _valid_md() + "\n该股换手率 0.62%，属幻觉指标。"
        result = validate.validate_commentary(md, _sample_facts())
        self.assertFalse(result.ok)
        num_errs = self._number_errors(result)
        self.assertTrue(any("0.62%" in e for e in num_errs))
        self.assertTrue(any("上下文" in e for e in num_errs))

    def test_number_provenance_blocks_unknown(self) -> None:
        md = _valid_md().replace("1308.0", "9999.9")
        result = validate.validate_commentary(md, _sample_facts())
        self.assertFalse(result.ok)
        self.assertTrue(any("数值未在事实块" in e for e in result.errors))

    def test_banned_word_blocked(self) -> None:
        md = _valid_md() + "\n这只股票必涨无疑。"
        result = validate.validate_commentary(md, _sample_facts())
        self.assertFalse(result.ok)
        self.assertTrue(any("违禁词" in e for e in result.errors))

    def test_missing_ai_label_blocked(self) -> None:
        md = _valid_md().replace(AI_LABEL, "本日实验记录")
        result = validate.validate_commentary(md, _sample_facts())
        self.assertFalse(result.ok)
        self.assertTrue(any("AI 生成" in e for e in result.errors))

    def test_missing_disclaimer_blocked(self) -> None:
        md = _valid_md().replace(DISCLAIMER, "")
        result = validate.validate_commentary(md, _sample_facts())
        self.assertFalse(result.ok)
        self.assertTrue(any("免责声明" in e for e in result.errors))


class GzhStyleTests(unittest.TestCase):
    def test_inline_styles_and_no_forbidden_tags(self) -> None:
        md = _valid_md()
        html = gzh_style.render_gzh_html(md, {"600519": "/tmp/x.png", "cover": "/tmp/c.png"})
        self.assertIn("line-height:1.75", html)
        self.assertIn("AI 生成", html)
        self.assertNotIn("<script", html.lower())
        result = gzh_style.validate_gzh_html(html, allow_pending=True)
        self.assertTrue(result.ok)

    def test_pending_images_replaced(self) -> None:
        html = '<img src="PENDING:cover" />'
        out = gzh_style.replace_pending_images(
            html, {"cover": "https://mmbiz.qpic.cn/test/cover/0"}
        )
        self.assertIn("mmbiz.qpic.cn", out)
        self.assertNotIn("PENDING:", out)


class WeChatFallbackTests(unittest.IsolatedAsyncioTestCase):
    async def test_48001_triggers_browser_fallback(self) -> None:
        from server.publish import publish_router

        cover = Path("cover.png")
        with patch(
            "server.publish.publish_router.publish_via_api",
            AsyncMock(side_effect=wechat_mp.WeChatMpError("无权限", errcode=48001)),
        ), patch(
            "server.publish.publish_router.browser_publisher.publish_via_browser",
            AsyncMock(return_value={"ok": True, "publish_mode": "browser"}),
        ), patch("server.publish.publish_router.get_settings") as mock_settings:
            mock_settings.return_value.wechat_publish_mode = "auto"
            mock_settings.return_value.wechat_appid = "app"
            mock_settings.return_value.wechat_appsecret = "sec"
            result = await publish_router.publish_article(
                run_id="run1",
                title="t",
                author="AlphaFlow",
                digest="d",
                html="<p>x</p>",
                cover_path=cover,
            )
        self.assertTrue(result.get("ok"))
        self.assertEqual(result.get("publish_mode"), "browser")

    def test_should_fallback_errcode(self) -> None:
        self.assertTrue(wechat_mp.should_fallback_to_browser(48001))
        self.assertTrue(wechat_mp.should_fallback_to_browser(40164))
        self.assertFalse(wechat_mp.should_fallback_to_browser(40001))


if __name__ == "__main__":
    unittest.main()
