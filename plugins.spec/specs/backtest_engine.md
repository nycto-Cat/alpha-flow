# backtest_engine

## 用途
基于 **Qlib 内置** `TopkDropoutStrategy`（Alphabet/TopkDropout 族）的因子日频回测。结果写入 Research 回测中心，供风控证据链挂载 `backtest_id`。

## 状态
**active**（`v1.0.0`）

## 工具

### run_factor_backtest
- 入参:
  - `factor_expression` — qlib 表达式，如 `Ref($close,5)/$close`
  - `topk` — 默认 50
  - `n_drop` — 默认 5（每天换仓只数）
  - `start` / `end` — `YYYY-MM-DD` 或年份（如 `2023`/`2024`）
  - `benchmark` — 默认 `sh000300`
- 执行链路: `ensure_qlib_init`（线程安全）→ 构建 signal → `TopkDropoutStrategy` → 解析 `report_normal` / `positions_normal` → 写入 `Backtest` / `BacktestResult` / `BacktestEquity` / `BacktestTrade`
- 出参 ToolResult:
  - `data.backtest_id` + 核心指标（年化/超额年化/最大回撤/夏普/换手等）
  - `summary` **仅一段核心指标**，禁止回灌净值全量序列
  - `source=plugin.backtest_engine.run_factor_backtest`

## 数据覆盖
- 当 `QLIB_DATA_DIR` 日历覆盖 `[start,end]`：走官方 `backtest_daily`
- 否则：兼容本地 TopkDropout 引擎（仍写入完整净值与持仓，meta 标注 engine），避免因数据滞后阻断 Research

## .env
- `QLIB_DATA_DIR`

## 新鲜度口径
- `category=compute`；跟随 Qlib 数据集覆盖末日

## 角色
- `quant_researcher.allowed_tools` 含 `run_factor_backtest`
