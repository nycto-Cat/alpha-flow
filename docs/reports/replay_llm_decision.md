# Agent 回测 LLM 决策层（decision_mode=llm）

## 模式

| 模式 | 说明 |
|------|------|
| **mechanical**（默认） | 信号层验证：候选池 as-of + 等权 TopK，与改造前行为一致 |
| **llm** | 决策层验证：同候选池 + LLM 决策 + guard rationale + 执行层不变 |

## 前视防火墙

- 行情/因子/资金流：复用 `build_market_bundle_asof`（trade_date ≤ t）
- 新闻：`KnowledgeItem.data_asof <= t`
- 禁止 `StockSnapshot` 注入 LLM 上下文（使用当日收盘价）
- 单测：`tests/test_replay_llm.py::TestContextFirewall`

## 知识截止守卫

- `.env`：`LLM_KNOWLEDGE_CUTOFF=2025-06-30`
- `window_start < cutoff` → run.params.contamination_risk=true + UI 警告

## 失败策略

LLM 超时/失败 → 当日**不新开仓**（持有不动），**不回退** mechanical。

## A/B 对比

`GET /api/research/signal-replay/compare?run_a=&run_b=`

## 审计

`signal_replay_decisions` 表 + `GET /api/research/signal-replay/{id}/decisions`

## 判读

历史 llm 回放是快速迭代工具，不是业绩承诺；最终裁判为模拟盘与前向验证。
