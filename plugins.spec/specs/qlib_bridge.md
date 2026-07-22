# qlib_bridge

## 用途
**研究数据集**插件（`compute/dataset`）：对接本地 Qlib 二进制数据，为因子挖掘与回测提供 `D.features` 面板与股票池。

**不提供实时行情**。实时行情 / 新闻由 `akshare_bridge` 负责。

## 状态
**active**（`v0.3.0`）：支持 `scripts/qlib_data_build.py` 全量/增量构建；未配置或日历缺失时 `data_coverage` 如实报告（不再伪造“今日”覆盖）。

## 工具列表

### list_instruments
- 入参: `market`（默认 `csi300`）
- 出参 ToolResult: `data.instruments[]` / `count`，`source=plugin.qlib_bridge.list_instruments`

### query_dataset_features
- 入参: `instruments`, `fields[]`（如 `$close`/`$volume`/`$factor`）, `start`, `end`
- 出参: 长表 `panel`（日期×标的×字段），供因子计算；对应 Qlib `D.features` 宽表查询

### data_coverage
- 入参: {}
- 出参: `last_trade_date`、`trading_days_behind`、`primary_source` / `source_label`、`coverage_text`
- 示例文案：`数据覆盖至 2026-07-22（来源：腾讯）`

## 数据构建管线
```bash
# 全量（东财 hist → 腾讯 → 新浪；CSV staging 断点续传 → DumpDataAll → 替换 QLIB_DATA_DIR）
uv run --no-sync python scripts/qlib_data_build.py --full
uv run --no-sync python scripts/qlib_data_build.py --full --universe csi300

# 增量（最近 5 个交易日，DumpDataUpdate，幂等）
uv run --no-sync python scripts/qlib_data_build.py --update
```

口径：OHLCV 存**不复权**；`$factor = qfq_close ÷ raw_close`。

## .env
- `QLIB_DATA_DIR` — Qlib 数据目录

## 定时任务
- `builtin_qlib_data_update`：每个交易日 **18:35** 调用 `--update`；失败写 run log + 推送告警；日志注明数据源

## 新鲜度口径
- `category=compute`
- 落后 **> 5 个交易日** → `stale`
- Plugins 卡片展示 `数据覆盖至 YYYY-MM-DD（来源：…）`

## 联动
- 个股全景页 K 线可切换「qlib 本地数据」（断网可读历史）
- `factor_toolkit` / 因子评估 job 经 `query_dataset_features` 取数
