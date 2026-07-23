# AlphaFlow

**本地部署的金融研究型多角色 Agent 平台** — 行情 · 因子 · 回测 · 证据链 · 风控门禁，一站打通。

<p align="center">
  <img src="./docs/images/01-dashboard.png" alt="工作台：自选股看板与主动消息" width="920" />
</p>

<p align="center">
  <b>研究辅助 · 非荐股工具</b><br/>
  <sub>Python 3.12 · FastAPI · React · PostgreSQL · Milvus · Neo4j · Qlib · AkShare</sub>
</p>

---

## 截图

> 图片位于 [`docs/images/`](./docs/images/)。若本地预览不显示，请用 GitHub / VS Code Markdown 预览打开本文件。

### 工作台

<img src="./docs/images/01-dashboard.png" alt="工作台" width="920" />

自选异动、今日简报、主动消息（经风控门禁推送）、数据新鲜度状态条。

### 行情中心 · 全 A 快照

<img src="./docs/images/02-stocks.png" alt="行情中心" width="920" />

结构化筛选 + 涨跌幅排序全市场表；右侧 **Agent 选股** 支持自然语言条件。

### 个股全景

<img src="./docs/images/07-stock-detail.png" alt="个股全景" width="920" />

报价盘口、日 K / 指标、分析卡片、发起多角色分析。

### 七大专家角色

<img src="./docs/images/04-roles.png" alt="角色" width="920" />

策略经理编排；数据 / 基本面 / 技术 / 量化 / 舆情 / 风控分工与工具白名单。

### 多角色会话

<img src="./docs/images/05-chat.png" alt="会话" width="920" />

WebSocket 会话、执行计划与工具痕迹。

### 研究验证 · 因子库

<img src="./docs/images/03-research.png" alt="因子库" width="920" />

因子 IC/ICIR、挖掘来源、三段评估曲线入口。

### 定时任务

<img src="./docs/images/06-jobs.png" alt="任务" width="920" />

APScheduler + PostgreSQL：行情归档、公告、因子挖掘、Qlib 增量等。

### 插件契约

<img src="./docs/images/08-plugins.png" alt="插件" width="920" />

`akshare_bridge` / 公告管道等插件状态、新鲜度与健康检查。

### 日期回看（历史收盘板）

<img src="./docs/images/09-stocks-asof.png" alt="历史日期回看" width="920" />

`stock_daily` 历史交易日全市场收盘查询。

---

## 为什么是 AlphaFlow

多数「AI 炒股」把 LLM 当黑盒荐股；AlphaFlow 反过来：

| 原则 | 做法 |
|------|------|
| **角色分工** | 策略经理编排，数据 / 基本面 / 技术 / 量化 / 舆情 / 风控各司其职 |
| **工具可审计** | 每步工具调用、数据源与 `data_asof` 可追溯 |
| **风控一票否决** | 对外输出经风控官门禁，禁止裸荐股措辞 |
| **数据多源降级** | 东财 → 新浪 / 腾讯 failover，新鲜度面板实时可见 |
| **本地可控** | `uv` + `.env`，外部存储自备，一条 CLI 统管前后端 |

---

## 核心能力

### 多智能体研究闭环
- **7 个内置角色**：策略经理、数据分析师、基本面研究员、技术分析师、量化研究员、舆情监控员、风控官
- 提示词 YAML 热加载（`agents/`），工具白名单按角色隔离
- WebSocket 会话：执行计划、工具痕迹、中断 / 重生成一目了然

### 全 A 行情与选股
- 实时快照 + **日期回看**（`stock_daily` 历史收盘板）
- 结构化筛选 + 自然语言 Agent 选股（`screen_stocks`）
- 个股：盘口、日/周/月 K、分时、MACD/KDJ/布林/RSI、图谱关联、发起分析

### 量化研究
- 因子挖掘（模板 / LLM / 另类数据 `Alt.*`）→ IC/ICIR/分层 → 去重入库
- Qlib 本地数据集构建与特征查询
- 回测中心、选股案例证据链

### 数据与运维
- AkShare 多源：行情、资讯、公告、基本面；失败自动降级
- 调度任务：收盘归档、新闻/公告管道、板块同步、因子挖掘…
- 数据新鲜度总览、插件契约（`plugins.spec`）、结构化日志

---

## 架构

```
┌──────────────────── web (Vite / React / ECharts) ────────────────────┐
│  工作台 · 行情 · 会话 · 角色 · 记忆 · 研究 · 模拟盘 · 插件 · 任务 · 日志 │
└───────────────────────────────┬──────────────────────────────────────┘
                                │ HTTP / WS :9101 → :9100
┌───────────────────────────────▼──────────────────────────────────────┐
│                     server (FastAPI · uv)                             │
│  Orchestrator · Roles · Tools · Scheduler · Plugins · Research       │
└───────┬───────────────────┬───────────────────┬──────────────────────┘
        │                   │                   │
   PostgreSQL            Milvus              Neo4j
   结构化 / 会话          向量知识库            公司图谱
        │
   Qlib 本地二进制数据集 · AkShare 多源行情
```

平台**不**安装、不启停外部存储；连接信息仅来自 `.env`。

---

## 快速开始

### 前置条件

- Python **≥ 3.12**，[uv](https://github.com/astral-sh/uv)
- Node.js（前端构建）
- 自备：**PostgreSQL ≥14**、**Milvus ≥2.4**、**Neo4j 5.x**
- OpenAI 兼容 LLM（本地 vLLM / 云端均可）

### 安装与启动

```bash
git clone <your-fork-or-repo> AlphaFlow
cd AlphaFlow

cp .env.example .env          # 填写 PG / Milvus / Neo4j / LLM
uv sync

cd web && npm install && npm run build && cd ..

uv run alphaflow start        # 后台启动 API + Web
uv run alphaflow status
```

| 服务 | 默认地址 |
|------|----------|
| API | http://127.0.0.1:9100 （`/api/health`、`/docs`） |
| Web | http://127.0.0.1:9101 |

```bash
uv run alphaflow logs -f api
uv run alphaflow stop
uv run alphaflow restart
uv run alphaflow dev          # 前台开发模式
```

> Windows 推荐全程使用 `uv run --no-sync …`，避免同步锁干扰。

---

## 目录结构

```
AlphaFlow/
├── agents/              # 角色 YAML + system prompts
├── server/              # FastAPI：编排 / 插件 / 行情 / 研究 / 调度
├── web/                 # React 前端
├── plugins.spec/        # 插件契约文档
├── scripts/             # 运维与回填 / README 截图脚本
├── docs/images/         # README 截图（勿删）
├── alembic/             # 数据库迁移
├── .env.example
└── alphaflow.py         # CLI 入口 → server.cli
```

---

## 常用脚本

```bash
# 数据库迁移
uv run --no-sync python -m alembic upgrade head

# 全 A 近 3 个月 stock_daily 历史回填（东财→新浪→腾讯，断点续传）
uv run --no-sync python scripts/backfill_stock_daily.py --months 3 --universe all

# 快速验证回填
uv run --no-sync python scripts/backfill_stock_daily.py --universe csi300

# Qlib 本地数据集构建
uv run --no-sync python scripts/qlib_data_build.py --full --universe csi300

# 重新抓取 README 截图（需 API/Web 已启动且行情有数据）
cd web && npm i -D playwright && npx playwright install chromium && cd ..
node scripts/capture_readme_screenshots.mjs
```

---

## 配置要点

详见 [`.env.example`](./.env.example)：

| 类别 | 变量示例 |
|------|----------|
| LLM | `ALPHAFLOW_LLM_BASE_URL` / `ALPHAFLOW_LLM_MODEL` |
| 服务 | `ALPHAFLOW_PORT=9100` / `ALPHAFLOW_WEB_PORT=9101` |
| 存储 | `ALPHAFLOW_DATABASE_URL` / `ALPHAFLOW_MILVUS_*` / `ALPHAFLOW_NEO4J_*` |
| Qlib | `QLIB_DATA_DIR` |
| 记忆 | `ALPHAFLOW_MEMORY_*` / `ALPHAFLOW_CARD_EXPIRE_DAYS` |

硬性约定：

- 依赖管理只用 **`uv`**（禁止 pip / requirements.txt）
- 凭据只放 **`.env`**，勿提交版本库

---

## 内置角色一览

| 角色 | 职责 |
|------|------|
| 策略经理 | 唯一对用户交互；拆解任务、调度专家、汇总结论 |
| 数据分析师 | 行情 / 财务拉取与指标计算，只陈述事实 |
| 基本面研究员 | 财报与行业解读，结论必须引用证据 |
| 技术分析师 | K 线与指标，信号需标注有效期 |
| 量化研究员 | 因子 IC/ICIR、回测、组合；禁止编造数字 |
| 舆情监控员 | 新闻 / 公告情感与事件摘要 |
| 风控官 | 对外输出审计，一票否决 |

---

## 文档

- 架构草图：[`docs/ARCHITECTURE.md`](./docs/ARCHITECTURE.md)
- 插件契约：[`plugins.spec/`](./plugins.spec/)
- 实施蓝图：`AlphaFlow_cursor_plan.md`（若仓库内提供）

---

## 免责声明

AlphaFlow **仅供投研学习与系统工程实践**，不构成任何投资建议或荐股。  
使用本软件产生的一切交易决策与后果，由使用者自行承担。

---

## License

未指定开源协议前，默认保留所有权利；二次分发请先与仓库维护者确认。
