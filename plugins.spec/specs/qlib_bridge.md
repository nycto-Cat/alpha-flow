# qlib_bridge

## 用途
**研究数据集**插件（`compute/dataset`）：对接已有 Qlib 本地数据，为因子挖掘与回测提供 `D.features` 面板与股票池。

**不提供实时行情**。实时行情 / 新闻由 `akshare_bridge` 负责。

## 状态
**stub**（接口 + 健康检查 + 数据集新鲜度；未配置 `QLIB_DATA_DIR` 时使用确定性 stub 面板，保证因子链路可跑通）

## 工具列表

### list_instruments
- 入参: `market`（默认 `csi300`）
- 出参 ToolResult: `data.instruments[]` / `count`，`source=plugin.qlib_bridge.list_instruments`

### query_dataset_features
- 入参: `instruments`, `fields[]`（如 `$close`/`$volume`/`$factor`）, `start`, `end`
- 出参: 长表 `panel`（日期×标的×字段），供因子计算；对应 Qlib `D.features` 宽表查询
- **不再**注册 / 覆盖 `query_kline` 或 `query_quote`

### data_coverage
- 入参: {}
- 出参: `last_trade_date`、`trading_days_behind`、是否超过 stale 阈值

## .env
- `QLIB_DATA_DIR` — Qlib 数据目录（缺失时前端红字提示；工具回落 stub 面板）

## 定时任务
- `builtin_qlib_data_update`：每个交易日 **18:30** 增量更新研究数据集（写更新标记；若目录内有 `update_incremental.py` 则执行）

## 新鲜度口径
- `category=compute`（数据集快照时效，非行情 quote）
- 与当前日期的差距按**交易日历**（简化：周一至周五）计算
- 落后 **> 5 个交易日** → `stale`（提醒跑数据更新 job）

## 联动
- `factor_toolkit` 的 `calc_ic` / `calc_icir` / `calc_layer_returns` 明确经 `query_dataset_features` 取数
- 因子评估 job（17:00）走同一链路
