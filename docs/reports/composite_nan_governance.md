# Composite NaN 防护与结算静默跳过治理 — 交付报告

**分支:** `v1.0`  
**日期:** 2026-08-03

## 变更摘要

| 模块 | 内容 |
|------|------|
| M1 `composite.py` | `winsorize_zscore` 截面无效返回 `None`；贡献循环跳过非有限 `z`/`contrib`；结果附带 `nan_factor_skips` |
| M2 显示层 | `top_factors_from_contribs` / `sanitize_top_factors`；`ResearchPage` 跳过非有限因子与 score |
| M3 存量 | `scripts/cleanup_agent_predictions_nan.py` 清理 `top_factors` JSONB 中 NaN 条目 |
| M4 结算 | `settle_predictions` 返回 `skipped_no_baseline` + WARNING；`backfill_missing_baselines` + CLI |

## M3 — 存量 NaN 污染统计

执行：`uv run python scripts/cleanup_agent_predictions_nan.py`（210 行扫描）

| 指标 | 数量 |
|------|------|
| 扫描行数 | 210 |
| `top_factors` 含 NaN 字面量 | **0** |
| 已更新 `top_factors` 行 | 0 |
| `score` 为 NaN 的行 | **0** |

**结论：** 当前库内无 JSONB NaN 字面量或 score NaN 历史行。UI 曾显示 `RESI60(NaN)` 来自**实时 composite 计算路径**（非持久化 JSON），已由 M1/M2 防护。

**score NaN 处置建议（若未来出现）：** 不自动改写历史 score；按 `predict_date` 分布人工决定重算或标注 `meta.score_invalid=true`。

## M4 — 基线补齐结果

执行：`uv run python scripts/backfill_agent_prediction_baselines.py`

| 指标 | 数量 |
|------|------|
| `price_at_predict IS NULL` 扫描 | 0 |
| 补齐成功 | 0 |
| 无法补齐（`settle_blocked=no_baseline_data`） | 0 |

**结论：** 存量预测行均已具备 PIT 基线，结算跳过计数当前为 0。

## nan_factor_skips 首次实跑观测

执行：`rank_by_composite(date_s='2026-07-31')`

```
ok: True
nan_factor_skips: {}   # 贡献层无 NaN 跳过
long: 20
```

**上游剔除（WARNING）：** 因子 `alt_flow_price_corr_10` 当日截面无效（std=0/全空），已从 `kept` 剔除——属于 z-score 管道问题，需在因子评估/截面回填侧另行排查，而非 composite 贡献层 NaN。

## 验证

- `uv run pytest` — 419 passed（Windows 临时目录清理 PermissionError 为 pytest 环境问题，用例全部通过）
- `npm run build`（web）— 成功
- 新增单测：`TestCompositeNanGuard`、`top_factors` NaN 过滤、`settle_predictions` baseline 跳过计数、`backfill_missing_baselines`

## 相关脚本

```powershell
uv run python scripts/cleanup_agent_predictions_nan.py --dry-run
uv run python scripts/backfill_agent_prediction_baselines.py --dry-run
```
