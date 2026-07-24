# backtest_engine

## 用途
基于 **Qlib 内置** `TopkDropoutStrategy` 的真实因子日频回测。结果写入 Research 回测中心，供风控证据链挂载 `backtest_id`。

## 状态
**active**（`v1.1.0`）— **禁止** synthetic / local mock fallback。

## 工具

### run_factor_backtest
- 入参:
  - `factor_expression` — qlib 表达式，如 `Ref($close,5)/$close`
  - `topk` / `n_drop` — 持仓与每日调出
  - `start` / `end` — `YYYY-MM-DD` 或年份
  - `benchmark` — 默认 `sh000300`（自动补齐指数 bins）
  - `universe` — 默认 `csi300`
- 校验:
  - 表达式可求值
  - `[start,end]` 必须在 Qlib 日历覆盖内，否则报错「数据仅覆盖至 X」
  - `topk <=` 股票池大小
- 执行链路: `ensure_qlib_init` → `backtest_daily` + `TopkDropoutStrategy` → 解析 `report_normal` → 写入 `Backtest*`
- 费用（显式写入 params / 结果页）: 佣金万 2.5（最低 5 元）+ 印花税 0.05%（卖出）
  - `open_cost=0.00025`，`close_cost=0.00075`，`min_cost=5`
- 出参: `backtest_id` + 年化/超额年化/夏普/最大回撤/波动率/换手；净值与沪深300同起点

## 数据覆盖
- 超出覆盖：**直接失败**（不再走本地/合成引擎）
- 缺失 `SH000300` / `csi300.txt` 时由 `server/market/qlib_benchmark.py` 自动补齐

## 验收
`uv run --no-sync python scripts/qlib_backtest_acceptance.py`
（同因子异区间 / 异因子同区间 / topk=10 vs 100 三组对比不得相等）

## .env
- `QLIB_DATA_DIR`

## 角色
- `quant_researcher.allowed_tools` 含 `run_factor_backtest`
