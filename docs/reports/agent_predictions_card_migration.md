# 历史预测迁移报告：analysis_cards → agent_predictions

执行时间：2026-08-03  
脚本：`scripts/backfill_agent_predictions_from_cards.py`  
映射逻辑：`server/research/migrate_predictions_from_cards.py`

## M1 摸底

### 抽样 3 张 `t1_prediction` 卡片（实际 key）

**样本 1** — `600674` @ 2026-07-31（无回检）

| 字段 | 内容 |
|------|------|
| `meta.kind` | `t1_prediction` |
| `meta.prediction_date` | `2026-07-31` |
| `meta.target_date` | `2026-08-03` |
| `meta.side` | `short` |
| `meta.score` | `-599.069095` |
| `meta.rank` | `10` |
| `meta.horizon` | `1` |
| `meta.contributions` | 含 Top3 因子明细（**不迁入 top_factors**） |
| `review_result` | `null` |

**样本 2** — `600118` @ 2026-07-30（有回检）

| review_result key | 示例值 |
|-------------------|--------|
| `pct_change` | `0.048366` |
| `hit` | `false` |
| `verdict` | `miss` |
| `baseline_price` / `review_price` | `54.79` / `57.44` |
| `prediction_date` / `target_date` | `2026-07-30` / `2026-07-31` |
| `reviewed_at` | ISO 时间戳 |

**样本 3** — `600930` @ 2026-07-29（有回检）

| review_result key | 示例值 |
|-------------------|--------|
| `pct_change` | `-0.002364` |
| `hit` | `true` |
| `verdict` | `hit` |

### 统计（全库 224 张卡片）

| prediction_date | 卡片数 |
|-----------------|--------|
| 2026-07-23 | 30 |
| 2026-07-24 | 30 |
| 2026-07-27 | 30 |
| 2026-07-28 | 30 |
| 2026-07-29 | 30 |
| 2026-07-30 | 30 |
| 2026-07-31 | 44 |

- **side 取值**：`meta.side` 仅为 `long` / `short`（`view` 为中文「看多/看空」）
- **horizon**：全部为 `1`
- **score 位置**：`meta.score`
- **有 review_result**：180 / 224

## M2 迁移脚本

```powershell
# 仅统计（7-23~7-29）
uv run python scripts/backfill_agent_predictions_from_cards.py --dry-run --start 2026-07-23 --end 2026-07-29

# 正式全量
uv run python scripts/backfill_agent_predictions_from_cards.py
```

### 字段映射

| agent_predictions | 来源 |
|-------------------|------|
| predict_date | meta.prediction_date |
| symbol | card.symbol（归一化为 6 位代码） |
| direction | meta.side（保留 long/short） |
| target_date | meta.target_date |
| score | meta.score |
| confidence | card.confidence |
| rationale | evidence 拼接（卡片正文） |
| rank | meta.rank |
| horizon | meta.horizon，默认 1 |
| source | `composite` |
| top_factors | `[]`（旧卡片不伪造） |
| ret_t1 / hit_t1 | review_result.pct_change / review_result.hit |
| price_at_predict / support_5d | PIT 补算（stock_daily / qlib，≤ predict_date） |

幂等：唯一约束 `(predict_date, symbol, horizon, source)` 冲突则跳过。

## M3 验证

### dry-run（2026-07-23 ~ 2026-07-29）

```
scanned=150  would_insert=150  skipped_existing=0  skipped_invalid=0
side_distribution={'long': 100, 'short': 50}
by_predict_date: 每日 30 条
```

### 正式执行（全量）

```
scanned=224  inserted=180  skipped_existing=44  skipped_invalid=0
```

`skipped_existing=44`：2026-07-31 已由 `persist_agent_predictions` 写入，未重复插入。

### SQL 逐日对比（2026-07-23 ~ 2026-07-29）

```
2026-07-23  30
2026-07-24  30
2026-07-27  30
2026-07-28  30
2026-07-29  30
```

与源卡片数一致。

### 抽查 2 条 PIT（2026-07-29）

| symbol | price_at_predict | stock_daily close (≤ predict_date) | ret_t1 | hit_t1 | top_factors |
|--------|------------------|--------------------------------------|--------|--------|-------------|
| 600930 | 4.23 | 4.23 @ 2026-07-29 | -0.002364 | true | [] |
| 600118 | 57.69 | 57.69 @ 2026-07-29 | -0.050269 | true | [] |

### 前端每日回看

- `/api/predictions/dates?limit=90` 应包含 2026-07-23 ~ 2026-07-29
- `top_factors` 历史行显示「—」（NULL/空数组，符合预期）
- 2026-07-31 的 30 条为新 pipeline 写入（含 top_factors），与历史迁移行区分

## PIT 纪律确认

- ✅ 未重新调用 LLM / 未用今日因子权重重算 score
- ✅ price_at_predict / support_5d 均通过 `trade_date <= predict_date` 查询
- ✅ analysis_cards **只读**，未修改

## 测试

```powershell
uv run pytest -q   # 全绿
```
