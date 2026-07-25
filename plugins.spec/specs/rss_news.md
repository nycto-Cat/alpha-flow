# rss_news

## 用途
财经 RSS 聚合入库。插件为薄封装，实现位于 `server/knowledge/connectors/rss.py`。

## 状态
**active**

## 工具
- `fetch_rss(url, limit)` — 抓取条目（不入库）
- `ingest_rss(url, limit)` — 抓取并走知识库入库流水线

## .env
无

## 限流与错误处理
- HTTP 超时/重试由 connectors 负责；演示回落受 `ALPHAFLOW_DEMO_TOOLS` 控制

## 新鲜度口径
- category=`news`；阈值 `ALPHAFLOW_FRESHNESS_NEWS_MIN`
- 成功调用 `fetch_rss` / `ingest_rss` 后更新 `last_data_asof`
