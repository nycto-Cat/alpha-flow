# M1 分支判定：empty_factor_cross_section 取证报告

**日期**: 2026-07-29  
**任务**: 信号回放 0 交易，断点 `empty_factor_cross_section`

---

## 1. 有效因子数量

| 指标 | 结果 |
|------|------|
| `SELECT COUNT(*) FROM factor_weights` | **311**（append-only 权重快照，非因子截面值） |
| `SELECT COUNT(*) FROM factors WHERE status='valid'` | **46** |

**结论：非分支 A**（学习环已产出可用因子）。

### 抽查 3 个有效因子

| 名称 | 表达式 | 创建日 | 最近评估 |
|------|--------|--------|----------|
| `alt_flow_price_corr_10` | `Alt.FlowPriceCorr(10)` | 2026-07-26 | 2026-07-29 |
| `llm_price_448bd77f` | `(Delta($close,5)-Mean(...))/Std(...)` | 2026-07-28 | 2026-07-29 |
| `alt_inflow_streak_10` | `Alt.InflowStreak(10)` | 2026-07-26 | 2026-07-29 |

---

## 2. Composite 打分因子值来源

**读取路径（修复前）**：

```
rank_by_composite (composite.py:446)
  → _load_valid_factors_sync (composite.py:305)   # factors + factor_weights + factor_evaluations
  → _factor_cross_section (composite.py:381)      # 逐因子、逐日
      → factor_mining._load_panel (factor_mining.py:199)
          → query_dataset_features (qlib_bridge)
```

**信号回放池构建**：

```
signal_replay.build_market_bundle_asof (signal_replay.py:~687)
  → rank_by_composite
  → build_candidate_pool (candidate_pool.py)
  → pool_empty_reason → empty_factor_cross_section (signal_replay.py:168)
```

**对比：预测回放可用路径**（未被 composite 使用）：

```
prediction_replay.preload_factor_panels (prediction_replay.py:261)
  → query_dataset_features (批量 OHLCV)
  → apply_expression / batched qlib fields / compute_cf_panels_for_specs
```

---

## 3. 因子值是否存表？

**PG 中含 factor 的表**（2026-07-29 查询）：

- `factors` — 因子元数据
- `factor_evaluations` — IC/ICIR 评估
- `factor_weights` — 权重快照
- `factor_mining_logs` — 挖掘日志

**不存在** `factor_cross_section*` / 因子日截面值表（修复前）。

因子值为 **即时计算**，非预计算存表；composite 使用的 `_load_panel` 路径对复杂 qlib 表达式返回 0 行（实测 `llm_price_448bd77f`：old=0，preload=80）。

---

## 4. 分支判定

| 分支 | 条件 | 判定 |
|------|------|------|
| **A** | 有效因子数 = 0 | ❌ 46 个 valid |
| **B** | 有存表但历史无数据 | ❌ 修复前无因子值表 |
| **C** | 应即时算但读不到 | ✅ **主因**：`_load_panel` 逐因子路径失效 |

**综合判定：分支 C（composite 读取 bug）+ 缺历史化存储（需新建表 + M2 回填）**

---

## 5. 修复方案（已实施）

1. **新建** `factor_cross_section_values`（migration 0029）— 按 `(factor_id, trade_date, universe, symbol)` 存截面值  
2. **`composite.rank_by_composite`** 改为批量 `load_factor_cross_sections_for_day` → DB 优先，miss 时走 `preload_factor_panels`（与 prediction_replay 同路径）  
3. **`scripts/backfill_factor_cross_section.py`** — 一次性历史化，checkpoint 断点续跑，PIT：输出仅 `trade_date ∈ [start,end]`

---

## 6. 日后每日截面产出机制

| 组件 | 是否写入截面表 |
|------|----------------|
| `builtin_factor_eval` | ❌ 仅写 factor_evaluations |
| `builtin_factor_mining` | ❌ 仅写 factors / mining_logs |
| `builtin_factor_reweight` | ❌ 仅写 factor_weights |
| **composite / signal_replay** | ✅ miss 时 preload 即时算；回填后读 DB |

**缺口**：调度器尚无 dedicated「每日截面 historization」任务。回放依赖 DB 缓存 + preload fallback；若需持久化每日截面，建议后续加 `builtin_factor_cross_section` 日 job。

---

## 7. PIT 合规说明

- `preload_factor_panels` 拉取 `load_start = start - lookback` 的 OHLCV 仅用于表达式计算；**写入/使用的截面值只取 `trade_date = t` 行**  
- 回填脚本 `persist_panels_for_range` / `run_backfill` 仅持久化 `[start, end]` 内各交易日截面  
- 与 `factor_mining._load_panel` 不同：不再 attach_forward_returns 用于打分

---

## 8. M2 回填结果（2026-04-30 → 2026-07-29，csi300）

| 指标 | 值 |
|------|-----|
| 有效因子 | 46 |
| 交易日覆盖 | 61 / 61（无 missing_dates） |
| 写入行数 | 213,356 |
| 跳过日 | 0 |

典型日行数：~3,360（42 因子 × 80 符号）或 ~4,560（46 因子 × 300 符号，CF/qlib 全截面日）。

---

## 9. M3 回放验证（修复后）

参数：`top_k=4`, `price_max=50`, `rule_based`, 止盈 5% / 止损 2.5% / 持有 3 天, `initial_cash=10000`

| 窗口 | raw_pool_n | priced_n / affordable_n | 交易 |
|------|------------|----------------------|------|
| 5 日 (2026-07-23→07-29) | **20 每日**（原 0） | 20 / 4 | 恢复 |
| 90 日 (2026-04-30→07-29) | **20 每日** | 随价过滤 2–4 | 恢复 |

`pool_empty_reason` 不再出现 `empty_factor_cross_section`；信号层漏斗已复活。
