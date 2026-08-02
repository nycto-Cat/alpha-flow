# 结算时机修复 + 方向配比 Regime 化 — 交付报告

**分支:** `v1.0`  
**日期:** 2026-08-03

## M1 — 结算时机修复

### 严格口径

- 目标日 `stock_daily` 覆盖率（distinct 个股 / 池规模 300）≥ **80%** 才允许批量结算
- 不达标 → `deferred_archive_pending`，**整批不写** ret/hit
- 单票停牌 → 允许 fallback：取 `predict_date < trade_date ≤ target` 的最近收盘，并写 `meta.settle_fallback_date_t*`
- 禁止 fallback 到 `predict_date` 当日（避免 ret=0 假阴性）

### 调度

- `close_snapshot`（15:35）成功后 **链式触发** `settle_predictions`
- 独立任务改为 **16:10 周一至五**（归档后兜底）

### 污染清理（已执行）

| predict_date | 清理行数 |
|---|---|
| 2026-07-31 | **30** |
| 2026-07-23 | 2 |
| 2026-07-24 | 1 |
| 2026-07-27 | 1 |
| 2026-07-30 | 1 |
| **合计** | **35** |

清理后 `ret_t1/hit_t1/ret_t5/hit_t5/settled_at` 置 NULL。

### 7-31 重结状态

- 目标日 2026-08-03 当前 archive 覆盖率 **0/300（0%）** → 正确 **延期**，30 行待归档后自动重结
- 其他已到期日行 resettle **5** 条成功

```powershell
uv run python scripts/cleanup_polluted_settlements.py --resettle
```

## M2 — Regime 配比

- 预测生成时读取 HS300 vs MA20（`prediction_regime_asof`，PIT）
- **bull**（指数 ≥ MA20）：long **20** / short **10**
- **bear**（指数 < MA20）：long **10** / short **20**（`PRED_SHORT_REGIME_LONG_N` / `PRED_SHORT_REGIME_SHORT_N`）
- `agent_predictions.regime` 列（bull/bear）+ composite 结果 `regime`/`regime_meta`

> 存量 210 行 `regime=NULL`；下次 T+1 生成任务起写入。首个 bear 日需等指数 < MA20 后观察落库。

## M3 — 统计口径

- `/api/predictions/stats` **仅读 agent_predictions**（废弃 analysis_cards 命中率）
- 响应含 `methodology`、`by_direction`、`by_regime`
- 前端统计页展示口径说明 + 分方向/regime 命中率卡片

## 验证

- `uv run pytest` — 全绿（Windows temp PermissionError 为环境问题）
- `npm run build` — 成功
- 单测：archive 延期、fallback 日期、regime 判定

## 相关文件

| 模块 | 路径 |
|---|---|
| 结算 | `server/research/agent_predictions.py`, `settlement_coverage.py` |
| Regime | `server/research/prediction_regime.py`, `composite.py` |
| 统计 | `server/research/prediction_stats.py` |
| 迁移 | `alembic/versions/0037_agent_predictions_regime.py` |
| 清理 | `scripts/cleanup_polluted_settlements.py` |
