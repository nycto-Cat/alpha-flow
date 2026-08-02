# LLM 结构化输出全链路推广 + risk_officer fail-closed

批次：P0-3（alphaflow_x_paperclip_improvements 路线图第一批）

## 迁移到 `llm_json` 的调用点

| 文件 | Before | After |
|------|--------|-------|
| `server/research/factor_mining.py:720-741` | `complete_text` + `_parse_json_array`（`raw[obj_s:obj_e+1]` 子串截取） | `llm_json(..., FactorCandidateList)` |
| `server/trading/auto_consult.py:226-247` | `provider.complete_json` 专家会诊 | `llm_json(..., ExpertConsultOutput)` |
| `server/trading/auto_consult.py:358-412` | `provider.complete_json` risk_officer + fail-open | `llm_json(..., RiskOfficerOutput)` + fail-closed |
| `server/trading/auto_trade.py:397-413` | `provider.complete_json` 策略经理 | `llm_json(..., StrategyManagerDecision)` |
| `server/trading/replay_llm.py` | （间接）`llm_decide` → `complete_json` | （间接）`llm_decide` → `llm_json`（行为不变） |

## 遗留旧解析入口（已标 deprecated）

| 入口 | 处置 |
|------|------|
| `ModelProvider.complete_json` | `@deprecated`，内部改调 `decode_json_payload` |
| `ModelProvider._parse_json_object` | `@deprecated`，保留供 orchestrator 等未迁移路径 |
| `factor_mining._parse_json_array` | 改为 `decode_json_payload` 包装，不再子串 slice |
| `server/core/orchestrator.py` | 仍用 `complete_json` — **待迁移** |
| `server/core/guardrails.py:risk_officer_review` | 仍用 `complete_json` — **待迁移** |
| `server/core/agent_loop.py` | 仍用 `complete_json` — **待迁移** |
| `server/memory/episodic.py` | 仍用 `complete_json` — **待迁移** |
| `server/knowledge/supply_chain_extract.py` | 仍用 `complete_json` — **待迁移** |

## 统一原因码（M5）

- `parse_error` — JSON/schema 校验失败（`server/core/llm_json.py`）
- `llm_unavailable` — 模型调用失败/超时（`llm_json` / risk_officer）
- `action_rationale_mismatch` — 动作与理由矛盾（`server/trading/llm_decision_parse.py`，replay/auto-trade 复用）

## risk_officer fail-closed（M4）

| 状态 | `risk_review.status` | `decision` 字段 | 行为 |
|------|---------------------|-----------------|------|
| 风控通过 | `risk_officer_pass` | `pass` | 原决策执行 |
| 风控 veto | `risk_officer_veto` | `veto` | 全 hold + 否决理由 |
| 风控不可用 | `risk_officer_unavailable` | `unavailable` | **fail-closed** 全 hold |

日志/UI 辅助：`risk_review_label()` → 「风控通过 / 风控 veto / 风控不可用」

### 历史数据口径说明

**本改动上线前**的 `auto_trade_logs.meta.risk_review.decision=pass` 中，若含 `risk_review_error` 字段，表示当时 fail-open 放行；**不应视为真实风控通过**。上线后新记录以 `status` 字段为准；历史不回改。

## 核心基建

- `server/core/llm_json.py` — 唯一推荐结构化 LLM 入口
- `server/core/llm_json_parse.py` — `decode_json_payload`（`JSONDecoder.raw_decode`，禁止 `raw[a:b]`）
- `server/core/llm_schemas.py` — Pydantic schema 定义
- `ModelProvider.complete_structured_text` — guided JSON / `response_format=json_object`

## 测试

- `tests/test_llm_json.py` — 合法/非法 JSON、schema 重试、llm_unavailable
- `tests/test_auto_consult.py` — fail-closed timeout、缺席专家
- 全量 pytest 绿

## 首次真实运行 risk_officer 状态

（部署后由 scheduler/auto_trade 首次运行写入 `auto_trade_logs.meta.risk_review.status`；本地单测已验证 `risk_officer_unavailable` 落库结构。）
