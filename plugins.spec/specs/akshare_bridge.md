# akshare_bridge

## 用途
平台实时数据源：A 股行情 / K 线 / 新闻 / 主要财务指标，以及中国宏观补充。

## 状态
**active**（`v0.2.0`）

## 工具
- `query_quote(symbol)` — `ak.stock_zh_a_spot_em` 个股实时快照（最新价/涨跌幅/今开/高低/成交量额/买卖盘）；`summary` 一句话压缩；**同名覆盖**演示版 `query_quote`
- `query_kline(symbol, start, end, adjust="qfq")` — `ak.stock_zh_a_hist` 日线；`summary` 含区间起止/最新收盘/区间涨跌/近 5 日走势
- `query_news(symbol, limit=20)` — `ak.stock_news_em`；返回标题+发布时间；自动入库知识库（`source=akshare.news.{代码}`）
- `query_financials(symbol)` — 财务摘要降级链：**东财** → **同花顺** → **新浪(stale-sina)**；按 A 股披露日历校验报告期，滞后则 `report_stale` 并尝试下一源；PE/PB 由最新价÷EPS(TTM)/BPS 推算，缺省字段不输出 None/nan
- `batch_query_quote(symbols)` — 多标的最新报价（内部循环 `query_quote`，上限 50）；注册于 `data_analyst.allowed_tools`
- `query_macro(name)` — 最近 24 个月宏观序列（PMI/CPI/PPI/社融/M2/失业率/进出口）
- `query_index(code)` — 指数最新收盘

## 代码归一
- 对外入参接受 `600519`
- 内部统一 `sh600519` / `sz000001`（`prefixed` 字段）

## 性能与可靠性
- 全部 akshare 调用：`asyncio.to_thread` + 单请求超时 **15s** + 失败重试 **2** 次（指数退避）
- 全市场快照降级链：**东财**（全字段，15s）→ **腾讯 qt.gtimg.cn**（缺 PB/行业，45s）→ **新浪**（价量，60s）；每源独立失败计数与 30 分钟回探；**60s** 内存缓存
- 腾讯/新浪源激活时：PB 由最新价÷BPS 异步补齐（标注 `PB(computed)`）；行业走本地/非东财映射
- 断网/超时返回友好 `ToolResult`（不崩溃）

## .env
无（依赖 `akshare` 包）

## 新鲜度口径
- `category=quote`
- 报告最近成功抓取时间与行情 `data_asof`
- **非交易时段不判 stale**（收盘后停在收盘时刻为正常；简化交易日历：工作日 09:30–11:30 / 13:00–15:00 Asia/Shanghai）

## 限流与错误处理
- 公共源限流；宏观单指标失败不阻断其余（写入 `data.errors`）
- 社融：公开接口为增量序列，平台计算同月同比并标注为「社融增量同比」
