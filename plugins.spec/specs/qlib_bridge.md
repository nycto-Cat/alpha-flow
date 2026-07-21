# qlib_bridge

## 用途
对接已有 Qlib 数据集，提供标的列表与 K 线查询。

## 状态
stub（骨架 + 健康检查 + freshness；K 线可回落本地演示行情）

## 工具列表
### list_instruments
- 入参: {}
- 出参 ToolResult: data.instruments[], summary, source=plugin.qlib_bridge.list_instruments, data_asof

### query_kline
- 入参: symbol:string, freq:string=day
- 出参 ToolResult: data.bars_preview, summary, source, data_asof

## .env
- QLIB_DATA_DIR — Qlib 数据目录（缺失时前端红字提示）

## 限流与错误处理
- 未配置目录时返回 stub 摘要，不抛未捕获异常
- 超时由上层 httpx/调用方控制（本期无远程）

## 新鲜度口径
- category=quote；stub 用本地演示行情时间戳；阈值 ALPHAFLOW_FRESHNESS_QUOTE_MIN
