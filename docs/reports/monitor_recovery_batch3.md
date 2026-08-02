# Monitor 延迟唤醒 + 任务恢复三分法（批次 3）

## 交付范围

| 模块 | 说明 |
|------|------|
| M1 | 迁移 `0035_monitors_recovery`：`monitors`、`recovery_issues`；`job_run_logs` 增 attempt/failure_class/scheduled_retry_at |
| M1 | `server/scheduler/monitors.py` 分钟轮询 + `GET/POST /api/monitors` |
| M2 | `minute_bars_watch` 15:00 创建 monitor → 就绪触发落库；分段 commit + 断点续传 |
| M3 | `server/scheduler/recovery.py` transient/persistent/unknown 三分法 + 恢复中心 API/UI |
| M4 | 单测 `test_monitors_recovery.py` |

## 分钟线机制对比

| 旧模型 | 新模型 |
|--------|--------|
| 固定 15:40 cron 批量落库 | 15:00 创建 `minute_bars_ready` monitor |
| 数据源未就绪 → 全天缺失 | 300s 轮询至 20:00，就绪即落库 |
| 中途失败全丢 | `replay_commit_every` 纪律分段进度 |

日志关键字：`minute_bars complete td=… ready_at=… done_at=…`

## recovery_issues 样例

```json
{"source_task":"builtin_capital_flow","failure_class":"transient","status":"open","error_summary":"connection timeout"}
{"source_task":"builtin_capital_flow","failure_class":"persistent","status":"open","error_summary":"parse error invalid payload"}
{"source_task":"job1","failure_class":"unknown","escalated":true,"status":"open"}
```

## 配置

- 沿用 `ALPHAFLOW_REPLAY_COMMIT_EVERY` 作为分钟线分段 commit 间隔
- `ALPHAFLOW_SCHED_YIELD_ON_REPLAY` 语义不变（`minute_bars` ingest 仍让路回放）

## 红线

- 采集/挖掘/会诊业务逻辑未改
- 无演示数据
