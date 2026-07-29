# 亏损交易逐笔尸检报告

**分析对象 run_id**: `588dc40c2f6c442b82fa55b27cc95ef7`
**基准 run_id**: `a54cb23989974775acfa2cd611863ed1`（报告中注明窗口差异）

## 0. 数据说明（M1）

| 字段 | 来源 | 说明 |
|------|------|------|
| signal_date | 推导 | 回放 rule_based 为**当日收盘成交**，signal_date = entry_date |
| entry_date / entry_price | trades JSONB | 已持久化 |
| exit_* / hold_days / ret_pct | trades JSONB | 已持久化 |
| composite 得分/排名 | 复算 | `rank_by_composite(as_of=entry_date)` |
| 行业 | stock_daily.industry | 入场日 |
| 指数 regime | 复算 | HS300 收盘 vs MA20（PIT：仅用 entry 日前数据） |

- 窗口: 2026-04-30 → 2026-07-29
- 参数: top_k=4, market_filter=ma20, stop=2.5%, take_profit=5.0%
- 平仓 60 笔, 胜率 35.0%, 盈亏比 1.0887, 期望 -1.05%, 超额 -8.53%
- 退出分布: {'expired': 23, 'trailing': 3, 'stop_loss': 26, 'take_profit': 8}

**产量/字段缺口**: 历史 run 未存 composite 排名，本报告通过复算补齐；未改策略逻辑。

## 1. 入场质量（M2）

### 1.1 入场日相对昨收涨幅（追涨/杀跌）

定义: `(entry_price - prev_close) / prev_close`，entry 为 signal 日收盘价。

| 分组 | n | 均值% | 中位% | 负向占比% |
|------|---|-------|-------|-----------|
| 全部 | 58 | 1.3132 | 0.7177 | 39.66 |
| stop_loss | 25 | 1.0029 | 0.12 | 48.0 |
| take_profit | 8 | 3.0399 | 1.4196 | 12.5 |

### 1.2 入场后首日收益（T+1 收盘 vs 入场价）

| 分组 | n | 均值% | 中位% | 负向占比% |
|------|---|-------|-------|-----------|
| 全部 | 60 | -0.4282 | -0.3241 | 60.0 |
| stop_loss | 26 | -3.0741 | -2.8911 | 88.46 |
| take_profit | 8 | 5.915 | 7.1638 | 12.5 |

### 1.3 stop_loss vs take_profit 对比

```json
{
  "stop_loss": {
    "count": 26,
    "entry_day_move": {
      "n": 25,
      "mean": 1.0029,
      "median": 0.12,
      "min": -8.3844,
      "max": 10.119,
      "pct_negative": 48.0
    },
    "first_day_ret": {
      "n": 26,
      "mean": -3.0741,
      "median": -2.8911,
      "min": -10.0,
      "max": 2.1073,
      "pct_negative": 88.46
    },
    "composite_rank": {
      "n": 26,
      "mean": 5.7692,
      "median": 6.0,
      "min": 1.0,
      "max": 13.0,
      "pct_negative": 0.0
    },
    "composite_score": {
      "n": 26,
      "mean": 1120.7704,
      "median": 1127.6391,
      "min": 580.0247,
      "max": 1777.1631,
      "pct_negative": 0.0
    },
    "hold_days": {
      "n": 26,
      "mean": 1.5769,
      "median": 1.0,
      "min": 1.0,
      "max": 3.0,
      "pct_negative": 0.0
    },
    "ret_pct": {
      "n": 26,
      "mean": -5.0057,
      "median": -4.5034,
      "min": -10.5164,
      "max": -3.0831,
      "pct_negative": 100.0
    }
  },
  "take_profit": {
    "count": 8,
    "entry_day_move": {
      "n": 8,
      "mean": 3.0399,
      "median": 1.4196,
      "min": -4.0404,
      "max": 10.0344,
      "pct_negative": 12.5
    },
    "first_day_ret": {
      "n": 8,
      "mean": 5.915,
      "median": 7.1638,
      "min": -1.9802,
      "max": 10.119,
      "pct_negative": 12.5
    },
    "composite_rank": {
      "n": 8,
      "mean": 7.875,
      "median": 7.0,
      "min": 3.0,
      "max": 16.0,
      "pct_negative": 0.0
    },
    "composite_score": {
      "n": 8,
      "mean": 943.1591,
      "median": 986.2499,
      "min": 544.9105,
      "max": 1231.4963,
      "pct_negative": 0.0
    },
    "hold_days": {
      "n": 8,
      "mean": 1.5,
      "median": 1.0,
      "min": 1.0,
      "max": 3.0,
      "pct_negative": 0.0
    },
    "ret_pct": {
      "n": 8,
      "mean": 7.5139,
      "median": 8.8042,
      "min": 4.2767,
      "max": 9.7478,
      "pct_negative": 0.0
    }
  }
}
```

### 1.4 市场环境：入场日 HS300 vs MA20（M2.4 必答）

```json
{
  "stop_loss_total": 26,
  "stop_loss_pct_of_all": 43.33,
  "stop_loss_by_regime": {
    "above_ma20": 26
  },
  "all_trades_by_regime": {
    "above_ma20": 60
  },
  "stop_loss_hold_days_le1": 15,
  "stop_loss_hold_days_le1_pct": 57.69,
  "immediate_stop_first_day_neg_pct": 100.0
}
```

**结论**: 止损 26 笔中，MA20 下方入场 0 笔，上方 26 笔。 全部交易 MA20 下方入场占比 0.0%。

## 2. 结构性归因（M3）

### 2.1 止损行业集中度

- 电力: 8 (30.77%)
- 银行Ⅱ: 3 (11.54%)
- 航运港口: 3 (11.54%)
- 航空机场: 2 (7.69%)
- 通信服务: 2 (7.69%)
- 煤炭开采: 1 (3.85%)
- 房地产开发: 1 (3.85%)
- 工程机械: 1 (3.85%)
- 一般零售: 1 (3.85%)
- 工业金属: 1 (3.85%)

### 2.2 因子贡献（composite 子因子均值）

**stop_loss Top 因子:**
- RESI30: mean_contrib=351.7864 (n=17)
- IMAX20: mean_contrib=307.9983 (n=12)
- RESI60: mean_contrib=304.0094 (n=9)
- IMAX30: mean_contrib=281.8842 (n=17)
- IMAX10: mean_contrib=274.6818 (n=15)
- RSQR10: mean_contrib=226.6184 (n=8)

**take_profit Top 因子:**
- RESI30: mean_contrib=422.8708 (n=4)
- IMAX20: mean_contrib=320.0344 (n=4)
- IMAX30: mean_contrib=302.8704 (n=5)
- RSQR10: mean_contrib=279.0084 (n=2)
- IMAX10: mean_contrib=276.6603 (n=7)
- RESI60: mean_contrib=221.9053 (n=2)

### 2.3 与基准 run 对比（交易频率假设）

⚠ 基准 run 窗口 `2026-07-01 → 2026-07-29`，与目标 90 天窗口**不完全相同**，对比为近似验证。

```json
{
  "target_closed": 60,
  "baseline_closed": 31,
  "extra_in_target": 59,
  "shared": 1,
  "only_baseline": 30,
  "extra_trades_ret": {
    "n": 59,
    "mean": -1.0587,
    "median": -2.0243,
    "min": -10.5164,
    "max": 9.7478,
    "pct_negative": 64.41
  },
  "shared_ret_target": {
    "n": 1,
    "mean": -0.2503,
    "median": -0.2503,
    "min": -0.2503,
    "max": -0.2503,
    "pct_negative": 100.0
  },
  "baseline_only_ret": {
    "n": 30,
    "mean": -0.895,
    "median": -0.9827,
    "min": -9.8377,
    "max": 5.445,
    "pct_negative": 66.67
  },
  "extra_exit_reasons": {
    "stop_loss": 26,
    "expired": 22,
    "take_profit": 8,
    "trailing": 3
  }
}
```

## 3. 核心结论（M4）

### 结论 1: 止损高发主因（按证据排序）

入场后首日即浮亏 > 信号日追涨 > 行业集中

**证据:** {"stop_first_day": {"n": 26, "mean": -3.0741, "median": -2.8911, "min": -10.0, "max": 2.1073, "pct_negative": 88.46}, "stop_entry_day_move": {"n": 25, "mean": 1.0029, "median": 0.12, "min": -8.3844, "max": 10.119, "pct_negative": 48.0}, "stop_industry_top3": [{"industry": "电力", "count": 8, "pct": 30.77}, {"industry": "银行Ⅱ", "count": 3, "pct": 11.54}, {"industry": "航运港口", "count": 3, "pct": 11.54}], "exit_dist": {"expired": 23, "trailing": 3, "stop_loss": 26, "take_profit": 8}}

### 结论 2: regime filter 在本窗口的预期拦截效果

本 run 已启用 market_filter=ma20。止损中 MA20 下方入场 0 笔、上方 26 笔；hold≤1 天即止损 15 笔 (57.69%)。 几乎全部入场发生在 MA20 上方，说明 filter 已放行；止损主因是入场后个股/市场回调，而非在均线下方抄底。

**证据:** {"stop_loss_total": 26, "stop_loss_pct_of_all": 43.33, "stop_loss_by_regime": {"above_ma20": 26}, "all_trades_by_regime": {"above_ma20": 60}, "stop_loss_hold_days_le1": 15, "stop_loss_hold_days_le1_pct": 57.69, "immediate_stop_first_day_neg_pct": 100.0}

### 结论 3: 多出交易的质量

目标 run 比基准多 59 笔（60 vs 31）。多出的交易平均收益 -1.0587%，退出原因分布 {'stop_loss': 26, 'expired': 22, 'take_profit': 8, 'trailing': 3}。 假设「交易越频繁亏得越多」在本对比中成立。

**证据:** {"target_closed": 60, "baseline_closed": 31, "extra_in_target": 59, "shared": 1, "only_baseline": 30, "extra_trades_ret": {"n": 59, "mean": -1.0587, "median": -2.0243, "min": -10.5164, "max": 9.7478, "pct_negative": 64.41}, "shared_ret_target": {"n": 1, "mean": -0.2503, "median": -0.2503, "min": -0.2503, "max": -0.2503, "pct_negative": 100.0}, "baseline_only_ret": {"n": 30, "mean": -0.895, "median": -0.9827, "min": -9.8377, "max": 5.445, "pct_negative": 66.67}, "extra_exit_reasons": {"stop_loss": 26, "expired": 22, "take_profit": 8, "trailing": 3}}

## 4. 改进建议（由人排序）

- **矩阵增加 first_day_filter / 入场日涨幅上限** — 预期影响: 降低入场后首日即止损比例 | 验证: 对比 stop_loss hold_days≤1 占比与 expectancy
- **矩阵对比 market_filter=none vs ma20（同 90 天窗口）** — 预期影响: 量化 regime filter 对交易次数与止损分布的净效应 | 验证: 跑 90 天 none 基准，复算 M2.4
- **收紧 max_entries_per_day 或提高 composite 阈值** — 预期影响: 减少低质量边际交易（验证多出交易假设） | 验证: extra_trades 均值 -1.0587% → 0
- **行业暴露上限（电力 等）** — 预期影响: 降低单一行业下跌簇止损 | 验证: 止损行业 HHI 下降

## 5. 复现

```powershell
uv run python scripts/trade_postmortem.py --run-id 588dc40c2f6c442b82fa55b27cc95ef7 --baseline-run-id a54cb23989974775acfa2cd611863ed1
```
