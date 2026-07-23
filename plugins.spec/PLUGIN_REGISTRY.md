# AlphaFlow 插件注册表

> 本文档对应 plan 第 3 章。接口契约：`server/plugins/base.py`；运行时注册表：`server/plugins/registry.py`。  
> 每个插件的详细规格见 `plugins.spec/specs/<name>.md`。

## 清单总览

| 插件 | 分类 | 状态 | 关键工具 | 所需 .env |
|---|---|---|---|---|
| qlib_bridge | compute/dataset | stub | list_instruments, query_dataset_features, data_coverage | QLIB_DATA_DIR |
| tushare_bridge | data | planned | query_indicators | TUSHARE_TOKEN |
| akshare_bridge | data | **active** | query_quote, query_kline, query_news, query_financials, query_macro, query_index | — |
| announcement_crawler | data | **active** | query_announcements, query_disclosure_schedule, fetch_announcement_pdf | — |
| rss_news | news | planned | fetch_rss | — |
| market_sentiment | news | planned | query_sentiment | — |
| tech_indicators | compute | **active** | calc_ma, calc_macd, calc_kdj, calc_bollinger | — |
| factor_toolkit | compute | stub | calc_ic, calc_icir, calc_layer_returns, mine_factors, evaluate_factor, list_valid_factors, rank_stocks_by_factor（数据经 qlib_bridge） | QLIB_DATA_DIR |
| valuation | compute | planned | calc_pe_pb | — |
| backtest_engine | compute | **active** | run_factor_backtest（Qlib TopkDropout） | QLIB_DATA_DIR |
| paper_trading | execution | planned（默认禁用） | — | — |
| broker_gateway | execution | planned（默认禁用） | — | BROKER_API_KEY, BROKER_API_SECRET |
| notifier | notify | **active** | notifier_status | — |

## 契约摘要

- 所有工具返回 `ToolResult`：`data` / `summary` / `source` / `data_asof`（强制）
- 每个插件实现 `tools()` / `handlers()` / `healthcheck()` / `freshness()`
- 新鲜度巡检 job 每 30min 调用各插件 `freshness()`，写入 `data_source_status`
- 前端 Plugins 页按分类展示；缺失 `.env` 项红字；健康检查可点

## 规格文件

- [qlib_bridge](specs/qlib_bridge.md)
- [tushare_bridge](specs/tushare_bridge.md)
- [akshare_bridge](specs/akshare_bridge.md)
- [announcement_crawler](specs/announcement_crawler.md)
- [rss_news](specs/rss_news.md)
- [market_sentiment](specs/market_sentiment.md)
- [tech_indicators](specs/tech_indicators.md)
- [factor_toolkit](specs/factor_toolkit.md)
- [valuation](specs/valuation.md)
- [backtest_engine](specs/backtest_engine.md)
- [paper_trading](specs/paper_trading.md)
- [broker_gateway](specs/broker_gateway.md)
- [notifier](specs/notifier.md)
