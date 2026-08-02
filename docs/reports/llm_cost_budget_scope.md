# LLM 成本事件流 + 预算双阈 + 插件权限收窄（批次 2）

## 交付范围

| 模块 | 说明 |
|------|------|
| M1 | 迁移 `0034_llm_cost_events`：`llm_cost_events`、`scope_violations` |
| M2 | `llm_json` 统一埋点：每次调用（含重试）写 cost event，fail-open |
| M3 | 软/硬阈预算、`GET/POST /api/system/llm-budget`、任务入口 `paused_by_budget` |
| M4 | 设置页「LLM 费用」+ 全站硬阈横幅 |
| M5 | `Tool.scope` + `run_tool(role_id=…)` 服务端校验 + `scope_violations` |
| M6 | `test_llm_cost` / `test_llm_budget` / `test_tool_scopes` + 既有 pytest |

## cost_events 样例行（结构）

三类任务经 `llm_json` 写入，字段示例：

```json
{"agent":"factor_mining","task_type":"mining","model":"…","provider":"local_vllm","input_tokens":1200,"output_tokens":380,"estimated":true,"cost_yuan":0,"latency_ms":842,"status":"ok"}
{"agent":"consult_data_analyst","task_type":"consult","…","status":"ok"}
{"agent":"replay_llm","task_type":"replay_decision","run_id":"…","…","status":"ok"}
```

- API 模型：`cost_yuan` 由 `LLM_PRICE_<MODEL>=input:output`（元/百万 token）计算
- 本地 vLLM：`cost_yuan=0`；无 usage 时 `estimated=true`，meta 标注 `chars/4`

## 预算暂停 / 恢复

- 当月累计 ≥ `LLM_MONTHLY_HARD_LIMIT_YUAN` → `app_settings.llm.budget.state.paused=true`
- 任务入口：`job_factor_mining`、`job_auto_trade`、`signal_replay`（llm 模式）、`llm_json` 调用边界
- 恢复：次月自动；或 `POST /api/system/llm-budget/resume` / UI「解除暂停」（写 `manual_override`）

## Scope 矩阵（角色 × 域）

| 角色 | 授权 scope | 典型 write_db 工具 |
|------|------------|-------------------|
| strategy_manager | read_data, write_db, network | assign_tag, add_watchlist |
| data_analyst | read_data, write_db, network | assign_tag |
| quant_researcher | read_data, write_db, network | mine_factors, evaluate_factor |
| fundamental_researcher | read_data, network | — |
| technical_analyst | read_data, network | — |
| sentiment_monitor | read_data, network | — |
| risk_officer | read_data | 无 write；assign_tag 等被拒绝 |

完整工具→域映射：`GET /api/system/scope-matrix`

## 配置项（.env）

```
LLM_MONTHLY_BUDGET_YUAN=50
LLM_MONTHLY_HARD_LIMIT_YUAN=100
LLM_BUDGET_ALERT_PCT=80
LLM_PRICE_<MODEL>=2.0:6.0
```

## 红线遵守

- 未改 LLM 业务提示词与决策逻辑
- 计量写库失败仅 WARNING，不中断 `llm_json` 返回
- 无演示数据写入 cost_events
