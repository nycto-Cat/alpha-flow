# AlphaFlow 插件注册表

> **本文件由脚本生成，禁止手改。**
> 生成命令：`uv run --no-sync python scripts/export_plugin_registry.py`
> 运行时单一事实源：`server/plugins/registry.py` → `get_plugins()`；契约：`server/plugins/base.py`。

## 清单总览

| 插件 | 分类 | 状态 | 关键工具 | 所需 .env | 新鲜度口径 |
|---|---|---|---|---|---|
| akshare_bridge | data | **active** | query_quote, query_kline, query_news, query_financials, query_macro, query_index | — | category=`quote`；status=`down`；quote=idle; kline=idle; news=idle; financials=idle; macro=idle |
| announcement_crawler | data | **active** | query_announcements, query_disclosure_schedule, fetch_announcement_pdf | — | category=`announcement`；status=`n/a`；尚未成功调用 |
| classification | data | **active** | query_boards, query_board_members, assign_tag, remove_tag, query_tags, query_by_tag | — | category=`data`；status=`n/a`；boards+tags PG；图谱 Concept BELONGS_TO |
| market_sentiment | news | planned | query_sentiment | — | category=`news`；status=`down`；planned |
| rss_news | news | **active** | fetch_rss, ingest_rss | — | category=`news`；status=`n/a`；active；实现位于 knowledge/connectors/rss |
| backtest_engine | compute | **active** | run_factor_backtest | QLIB_DATA_DIR | category=`compute`；status=`fresh`；Qlib 数据覆盖 2024-01-02→2026-07-23，落后 1 个交易日 |
| factor_toolkit | compute | **active** | calc_ic, calc_icir, calc_layer_returns, mine_factors, evaluate_factor, list_alt_families, seed_alt_factors, rank_stocks_by_factor, list_valid_factors, rank_by_composite | QLIB_DATA_DIR | category=`compute`；status=`n/a`；指标本地计算；面板经 qlib_bridge.query_dataset_features |
| qlib_bridge | compute | **active** | list_instruments, query_dataset_features, data_coverage | QLIB_DATA_DIR | category=`compute`；status=`fresh`；数据覆盖至 2026-07-23（来源：腾讯） |
| tech_indicators | compute | **active** | calc_ma, calc_macd, calc_kdj, calc_bollinger, calc_rsi, calc_cci, calc_mom, calc_wmsr, calc_kst | — | category=`compute`；status=`n/a`；本地计算，随行情输入刷新 |
| valuation | compute | planned | calc_pe_pb | — | category=`fundamental`；status=`down`；planned |
| broker_gateway | execution | planned（默认禁用） | — | BROKER_API_KEY, BROKER_API_SECRET | category=`execution`；status=`n/a`；planned，默认禁用 |
| paper_trading | execution | planned（默认禁用） | — | — | category=`execution`；status=`n/a`；planned，默认禁用 |
| notifier | notify | **active** | notifier_status | — | category=`notify`；status=`fresh`；WS clients=0 |

## 契约摘要

- 所有工具返回 `ToolResult`：`data` / `summary` / `source` / `data_asof`（强制）
- 每个插件实现 `tools()` / `handlers()` / `healthcheck()` / `freshness()`
- 新鲜度巡检 job 每 30min 调用各插件 `freshness()`，写入 `data_source_status`
- 前端插件页直接读取 `GET /api/plugins`（运行时注册表），不读本文档

## 规格文件

- [akshare_bridge](specs/akshare_bridge.md)
- [announcement_crawler](specs/announcement_crawler.md)
- [classification](specs/classification.md)
- [market_sentiment](specs/market_sentiment.md)
- [rss_news](specs/rss_news.md)
- [backtest_engine](specs/backtest_engine.md)
- [factor_toolkit](specs/factor_toolkit.md)
- [qlib_bridge](specs/qlib_bridge.md)
- [tech_indicators](specs/tech_indicators.md)
- [valuation](specs/valuation.md)
- [broker_gateway](specs/broker_gateway.md)
- [paper_trading](specs/paper_trading.md)
- [notifier](specs/notifier.md)

## 数据源选型原则

- **全部数据源必须免费可用**：akshare、巨潮资讯、腾讯、新浪、乐咕、百度等公开接口。
- **付费源不纳入规划**：Tushare / Wind / iFinD 等不进入插件注册表与路线图。
- **历史说明**：`tushare_bridge` 已于 **v1.0 前移除**——依赖付费积分与 Token，与本平台「免费可复现」原则冲突；基本面/财务改由 `akshare_bridge.query_financials` 等免费链路承担。
