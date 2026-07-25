# AlphaFlow Architecture

> 随产品演进补充。平台不安装、不启停外部存储；连接信息仅来自 `.env`。

```
web (Vite/React/ECharts)  ←HTTP/WS→  server (FastAPI · uv)
                                           │
                    ┌──────────────────────┼──────────────────────┐
               PostgreSQL              Milvus                  Neo4j
            会话/卡片/因子/日线       向量知识库            公司–行业图谱
                                           │
                              Qlib 本地数据 · AkShare 多源
```

## 关键路径

| 路径 | 说明 |
|------|------|
| Orchestrator | 角色调度 → 工具调用 → 草稿 → `run_risk_gate` → 定稿 / VETO 重写 |
| Risk Gate | 数字 / 时效 / 证据链 / 因子 `evaluation_id` / 违规措辞；info 级不进 VETO 文案 |
| Research | 因子三段评估、复合 T+1 预测、回测 |
| Memory / KG | 卡片与情节记忆；图谱概览分层抽样，检索走邻域 |
| Loop bridge | `server/core/loopref.py`：工作线程经主 loop 跑协程，避免跨 loop |

## 默认端口

- API `9100` · Web `9101`
