# AlphaFlow

本地部署的金融研究型多角色 Agent 平台。

## 硬性约定

- 依赖管理：`uv`（禁止 pip / requirements.txt）
- 配置：`.env`（见 `.env.example`）
- 目录：`server/`（后端）、`web/`（前端）
- 进程：`uv run alphaflow start|stop|restart|status|logs|dev` 一条命令统管前后端
- 外部存储：PostgreSQL / Milvus / Neo4j 由你自备，平台只连接与结构初始化（不使用 Docker）

## 快速开始

```bash
cp .env.example .env   # 填入 PG / Milvus / Neo4j 与模型地址
uv sync
cd web && npm install && cd ..
uv run alphaflow start
uv run alphaflow status
```

- API：`http://127.0.0.1:9100`（`/api/health`、`/docs`）
- Web：`http://127.0.0.1:9101`

```bash
uv run alphaflow stop
uv run alphaflow logs -f api
uv run alphaflow dev          # 前台开发模式
```

## 文档

- 实施蓝图：`AlphaFlow_cursor_plan.md`
- 架构说明：`docs/ARCHITECTURE.md`（后续里程碑补充）
