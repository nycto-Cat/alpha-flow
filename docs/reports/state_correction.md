# 模拟盘「状态修正」实现说明（M4/M5）

## 方案口径

- **成交记录不可变**：`trade_records` 任何接口不得 UPDATE/DELETE。
- **修正入口**：持仓成本价、账户现金；全部写入 `state_corrections` 审计表（只追加）。
- **账目不变式**：`cash ≈ initial_cash + Σ(成交现金流) + Σ(修正 diff)`，偏差 > 0.01 时 `GET /api/simulation/reconcile` 返回 WARNING。

## 派生数据

| 数据 | 策略 |
|------|------|
| 账户卡片（现金/总资产/累计收益） | 修正后即时更新；提交成功触发 `settle_daily(today)` |
| 日终净值 `trade_account_daily` | 当日及以后快照 `meta.nav_stale=true`；历史 stale 由结算任务重算 |
| **已平仓历史盈亏** | **不因成本修正而改写**；已平仓错账路径 = **修正现金** + 理由注明 |

## 已平仓错账

无法通过「修正成本」（无持仓）处理的历史错账，使用 `POST /api/simulation/account/correct_cash`，在 `reason` 中说明对应交易与原因。

## 验证

单测：`tests/test_state_correction.py`（场景 A–D、幂等 stale、对账不变式）

## 与旧「成交价修正」关系

逐笔改成交价方案已废止；`trade_price_corrections` 表保留但不再暴露 API/UI。新功能见 `state_corrections` + 本报告。
