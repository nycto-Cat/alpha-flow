# AlphaFlow — 金融多角色 Agent 平台 · Cursor 实施计划（v2）

> 本文档是给 Cursor 的完整实施蓝图。请严格按照本文件执行，不要自行缩减功能、不要以"MVP"为由跳过任何模块。
> 所有里程碑（M0–M7）都是最终目标的一部分，必须全部完成。

---

## 0. 项目定位

AlphaFlow 是一个**本地部署的金融研究型多角色 Agent 平台**：

- 7 个内置专家角色协作完成金融分析任务，风控官对一切输出拥有一票否决权
- 记忆/RAG/知识图谱构建在外部专业存储之上：**PostgreSQL + Milvus + Neo4j**
- 知识库**全自动入库**：资讯、公告、研报、会话结论、分析卡片均由流水线自动沉淀，无需人工干预
- 内置定时任务系统，Agent 可主动发起任务和对话（开盘前简报、收盘复盘、盯盘告警、数据新鲜度巡检）
- **研究验证体系**：用户在界面上可以直接判断——选股是否合理（证据链）、量化因子是否合理（IC/ICIR/分层）、是否有回测结果（净值曲线/指标）、行情与资讯是否最新（新鲜度监控）
- 插件/工具层本期交付**清单与接口规格**（代码骨架 + 两个无外部依赖的真实实现）
- 定位是**研究辅助工具**，不提供荐股表述；所有数字必须来自工具返回并带来源标注

### 硬性技术约定（不可更改）

| 项 | 约定 |
|---|---|
| 项目根目录 | `AlphaFlow/` |
| Python 管理 | **uv**（pyproject.toml），禁止 pip/requirements.txt |
| 配置文件 | **.env**（提供 .env.example），所有配置项从 .env 读取，代码内不出现硬编码 |
| 前后端目录 | 前后端都在根目录下，**禁止出现 `frontend/`、`backend/` 这种命名**，后端用 `server/`，前端用 `web/` |
| 进程管理 | **一条命令统一管控前后端**：`alphaflow start / stop / restart / status` 同时拉起/停止后端 API 与前端服务，PID 文件管理，启动后不占住终端（见第 6 章） |
| 模型接入 | OpenAI 兼容接口（默认指向本地 vLLM，如 http://127.0.0.1:8000/v1），每个角色可覆盖模型 |
| 后端框架 | FastAPI + WebSocket（**token 级流式输出**，见 2.5） |
| 前端 | React + TypeScript + Vite + Tailwind CSS，UI 使用 impeccable skill 实现（见第 8 章设计规格） |
| 关系数据库 | **PostgreSQL**（会话/消息/卡片/因子/回测/任务/工作记忆，SQLAlchemy 2.x + asyncpg + Alembic 迁移） |
| 向量库 | **Milvus**（用户自备的外部服务，pymilvus 连接，支持 URI + Token 鉴权；embedding 走 OpenAI 兼容接口） |
| 图数据库 | **Neo4j**（官方 Python driver，Cypher 查询） |
| 定时任务 | APScheduler，jobstore 持久化到 **PostgreSQL**（SQLAlchemyJobStore） |
| 外部服务 | PostgreSQL / Milvus / Neo4j 均为**用户自备的外部服务**，地址与凭据只通过 .env 提供（配置与自检要求见附录 A）。平台**不负责依赖的安装与启停**，只做连接、结构初始化（Alembic 迁移 / Neo4j 约束 / Milvus collection）与连通性检查。全程不使用 Docker，连接信息禁止写死 |

---

## 1. 目录结构

```
AlphaFlow/
├── .env.example                  # 全部配置项及注释（含 PG/Milvus/Neo4j 连接）
├── pyproject.toml                # uv 项目定义
├── alphaflow.py                  # 统一 CLI（start/stop/restart/status/logs，统管前后端）
├── README.md
├── server/                       # 后端（FastAPI）
│   ├── main.py
│   ├── config.py                 # .env 加载与校验（pydantic-settings）
│   ├── api/                      # REST/WS：sessions, roles, memory, graph, jobs,
│   │                           #   plugins, factors, backtests, freshness, settings
│   ├── core/
│   │   ├── agent_loop.py         # 规划-执行式 Agent 循环（见 2.3）
│   │   ├── orchestrator.py       # 多角色编排与风控门禁
│   │   ├── model_provider.py     # OpenAI 兼容客户端封装（流式）
│   │   ├── stream.py             # 流式协议：role_start/token/tool_call/card/done 事件
│   │   └── guardrails.py         # 数字校验、来源引用、风险措辞、数据过期拦截
│   ├── memory/
│   │   ├── working.py            # 工作记忆（持仓/自选股/会话状态）→ PostgreSQL
│   │   ├── episodic.py           # 会话结束后自动总结入库
│   │   ├── cards.py              # 分析卡片（生成/存储/检索/到期回检）
│   │   ├── graph.py              # 知识图谱读写（Neo4j）
│   │   └── retriever.py          # 混合检索（Milvus + PG FTS + 图谱扩展 + 时间衰减）
│   ├── knowledge/
│   │   ├── ingest.py             # 自动入库流水线（见 4.7）
│   │   ├── chunker.py            # 文档切分（研报/公告/新闻）
│   │   └── connectors/           # rss、公告、文件上传等接入器
│   ├── research/
│   │   ├── factors.py            # 因子库与因子评估（IC/ICIR/分层，见第 7 章）
│   │   ├── backtests.py          # 回测记录与结果（见第 7 章）
│   │   └── freshness.py          # 数据新鲜度监控（见 7.4）
│   ├── scheduler/
│   │   ├── manager.py            # APScheduler（PG jobstore）、job CRUD、日志
│   │   └── builtin_jobs.py       # 内置任务（见第 5 章）
│   ├── plugins/
│   │   ├── base.py               # 插件接口契约
│   │   └── registry.py           # 注册表（从 plugins.spec 加载清单）
│   └── storage/
│       ├── db.py                 # PostgreSQL 引擎/会话/Alembic
│       ├── milvus.py             # Milvus collection 初始化
│       └── neo4j.py              # Neo4j driver/约束初始化
├── web/                          # 前端（React + Vite + TS + Tailwind + impeccable）
│   └── ...                       # 页面结构见第 8 章
├── agents/                       # 内置角色定义（YAML，可热加载）
│   ├── strategy_manager.yaml
│   ├── data_analyst.yaml
│   ├── fundamental_researcher.yaml
│   ├── technical_analyst.yaml
│   ├── quant_researcher.yaml
│   ├── sentiment_monitor.yaml
│   └── risk_officer.yaml
├── plugins.spec/                 # 插件与工具清单及需求规格
│   ├── PLUGIN_REGISTRY.md
│   └── specs/*.md
├── data/                         # 运行时小文件（pid/logs，gitignore；业务数据全在外部库）
└── docs/
    ├── ARCHITECTURE.md
    └── ROLES.md
```

---

## 2. 核心运行机制

### 2.1 内置角色（agents/*.yaml）

每个角色 YAML 字段：

```yaml
id: data_analyst
name: 数据分析师
builtin: true
description: ...
system_prompt_file: prompts/data_analyst.md
model: null                # null=用全局默认，可覆盖
allowed_tools: [query_quote, query_financials, calc_indicator]
memory_policy:
  read: [working, cards, graph, knowledge]
  write: [cards]
can_delegate_to: []        # 可调度哪些角色
max_iterations: 10
output_schema: AnalysisCard
```

7 个内置角色职责：

| 角色 | 职责 | 工具权限 | 特殊约束 |
|---|---|---|---|
| 策略经理 strategy_manager | 接收用户任务→拆解→调度其他角色→汇总结论 | 全部（只读调度） | 唯一可与用户直接对话的内置角色；**选股结论必须输出完整证据链**（见 7.1） |
| 数据分析师 data_analyst | 拉行情/财报数据、算指标、输出结构化数据 | 查询+计算类 | 只输出数据事实，不下结论 |
| 基本面研究员 fundamental_researcher | 财报解读、行业分析、研报综合 | 查询+知识库检索 | 结论必须引用卡片/图谱/知识库来源 |
| 技术分析师 technical_analyst | K线形态、技术指标、择时信号 | 行情+计算类 | 必须标注信号时效 |
| 量化研究员 quant_researcher | 因子构建与评估、策略回测、组合分析 | 因子/回测/计算类 | 因子结论必须附 IC/ICIR；策略结论必须附回测指标（见 7.2/7.3） |
| 舆情监控员 sentiment_monitor | 新闻/公告/异动监控与摘要 | 资讯类 | 只报事实+情绪打分，不给买卖建议 |
| 风控官 risk_officer | **审核所有对外输出**：数字校验、风险揭示、证据链完整性、数据时效、违规措辞 | 无（规则引擎+LLM复核） | 拥有一票否决权，见 2.2 |

用户可在 UI 上基于内置角色为模板创建自定义角色（新建 YAML），平台不限制角色数量。

### 2.2 编排流程与风控门禁（orchestrator.py）

```
用户消息
  → 策略经理（生成执行计划：步骤清单 + 每步负责角色）
  → 各专家角色并行/串行执行（子任务上下文隔离，只回传结论摘要）
  → 策略经理汇总初稿
  → 【风控门禁 · 代码强制，非 LLM 自由决定】
      1. guardrails 数字校验：回复中每个数字必须能在本轮工具返回中找到，否则打回
      2. 数据时效检查：引用的行情/资讯超过新鲜度阈值 → 强制附"数据可能过期"警示或打回
      3. 证据链检查：选股/策略类结论必须关联分析卡片（选股）或回测记录（策略），缺则打回
      4. 风险措辞检查：禁止"稳赚/必涨/荐股"类表述，自动替换或拦截
      5. 风控官 LLM 复核：仓位/止损/风险揭示是否完整，给出 PASS / VETO + 理由
  → VETO 则附理由打回策略经理重写（最多 2 次，仍不过则输出"无法给出合规结论"+原因）
  → PASS 后输出，并自动生成分析卡片写入记忆层
```

### 2.3 Agent 循环（agent_loop.py）—— 防止迭代失控

不采用自由 ReAct 循环，采用**规划-执行**模式：

1. 收到任务先由 LLM 生成**固定步骤清单**（≤6 步），随后逐步执行，每步调用确定性工具
2. 重数据子任务（如"拉取并分析财报"）派生子 Agent 执行，主上下文只接收摘要
3. **工具结果摘要化**：工具返回大段数据（如 500 行 K 线）前，先由代码压缩成关键摘要再喂给 LLM
4. **循环检测**：同一工具+同参数连续调用 2 次无新信息 → 强制换路径或返回阶段性结论
5. 迭代上限从 .env 读取（`ALPHAFLOW_MAX_ITERATIONS`，默认 30），达到上限时输出结构化阶段结论而非裸错误

### 2.4 主动能力

Agent 可通过两个入口主动行动：
- **定时任务**（第 5 章）：job 触发 → 执行指定角色/工作流 → 结果写入会话并推送到前端
- **事件触发**：舆情监控员发现自选股的重大公告/异动 → 风控官过滤 → 主动创建会话推送

### 2.5 流式输出与会话连贯性（硬性体验要求）

对话必须**token 级流式**且多角色输出连贯不跳变：

1. **传输**：WebSocket 单连接复用；后端定义统一事件协议（server/core/stream.py）：
   ```
   session_start → plan(steps) → [role_start(role) → token* → tool_call → tool_result → role_end]* → risk_gate(pass/veto) → card_new* → done
   ```
2. **模型层**：model_provider 一律走 streaming 调用；工具执行期间推送"正在调用 xx 工具"占位事件，禁止长时间静默
3. **前端渲染**：
   - 打字机缓冲队列平滑渲染（token 到达不均匀时不出卡顿/猛跳）
   - 角色切换时以角色分隔块自然衔接，顺序严格按事件流，不重排
   - 自动滚动跟随；用户上翻时暂停跟随，回到底部恢复
   - 支持**中断生成**（abort 后保留已生成内容）与**重新生成**
   - 断线重连：WS 断开后自动重连并拉取当前会话快照补齐
4. **验收场景**：一次涉及 3 个角色的完整分析，全程文字持续流出、角色块按序出现、无整段空白等待

---

---

## 3. 插件与工具层（本期交付：清单 + 接口规格 + 代码骨架，部分实现）

### 3.1 插件接口契约（server/plugins/base.py，本期必须实现）

```python
class PluginSpec(BaseModel):
    name: str
    version: str
    category: Literal["data", "compute", "news", "execution", "notify"]
    description: str
    env_keys: list[str]          # 需要的 .env 配置项
    status: Literal["planned", "stub", "active"]

class ToolResult(BaseModel):
    data: Any
    summary: str                 # 给 LLM 的压缩摘要（必填，防止上下文爆炸）
    source: str                  # 来源标识（引用强制）
    data_asof: datetime          # 数据时间戳（引用强制 + 新鲜度检查依据）

class AlphaFlowPlugin(ABC):
    spec: PluginSpec
    @abstractmethod
    def tools(self) -> list[Tool]: ...
    @abstractmethod
    def healthcheck(self) -> bool: ...
    @abstractmethod
    def freshness(self) -> FreshnessReport: ...   # 报告该数据源最近成功更新时间与数据截止时间
```

所有工具返回必须是 `ToolResult`，**summary/source/data_asof 三字段强制**，供风控门禁做引用校验和时效检查。每个数据类插件必须实现 `freshness()`，供新鲜度监控（7.4）采集。

### 3.2 plugins.spec/PLUGIN_REGISTRY.md（本期核心交付物）

为每个插件写一份需求规格（`plugins.spec/specs/<name>.md`），包含：用途、工具列表（名称/入参/出参 schema）、所需 .env 配置、限流与错误处理、依赖的数据源、新鲜度口径、状态（planned）。清单如下：

**数据类（data）**
| 插件 | 用途 | 关键工具 | 状态 |
|---|---|---|---|
| qlib_bridge | 行情/数据集（对接已有 Qlib） | query_quote, list_instruments, query_kline | stub（骨架+健康检查+freshness） |
| tushare_bridge | A股财报/基本面 | query_financials, query_indicators | planned |
| akshare_bridge | 免费行情/宏观补充 | query_macro, query_index | planned |
| announcement_crawler | 交易所公告（接知识库自动入库） | query_announcements | planned |

**资讯类（news）**
| 插件 | 用途 | 状态 |
|---|---|---|
| rss_news | 财经新闻 RSS 聚合（接知识库自动入库） | planned |
| market_sentiment | 舆情热度/龙虎榜 | planned |

**计算类（compute）**
| 插件 | 用途 | 状态 |
|---|---|---|
| tech_indicators | MACD/KDJ/布林/均线（本地计算，无外部依赖） | active（本期实现） |
| factor_toolkit | 因子计算与评估接口（IC/ICIR/分层，计算逻辑本地实现，数据经 qlib_bridge 注入） | stub（接口+指标计算本期实现） |
| valuation | PE/PB/DCF 估值模型 | planned |
| backtest_engine | 策略回测（基于 Qlib） | stub（结果模型与导入本期实现，引擎见第 7 章） |

**执行/通知类（execution / notify）**
| 插件 | 用途 | 状态 |
|---|---|---|
| paper_trading | 模拟盘（本地账本，PG 存储） | planned（默认禁用） |
| broker_gateway | 真实券商接口 | planned（默认禁用，预留） |
| notifier | 平台内推送/WebSocket 广播 | active（本期实现，用于主动消息） |

每个插件在前端"插件"页展示为卡片：名称、分类、状态、所需配置（缺失的 .env 项高亮）、健康检查结果、**数据新鲜度**。

---

## 4. 记忆与知识库（外部存储高规格版）

存储分层：**PostgreSQL（一切结构化数据）/ Milvus（向量）/ Neo4j（图谱）**。三个外部服务的连接健康检查在启动时执行，任一不可达给出明确错误与修复提示。

### 4.1 工作记忆（working → PostgreSQL）
- 当前持仓、自选股清单、进行中的任务、会话内实体（提到的股票/行业）
- 会话间共享，前端"记忆"页可查看和手动编辑

### 4.2 情景记忆（episodic → PostgreSQL + Milvus）
- **每次会话结束（或每 N 轮）自动触发总结流水线**：提取本轮讨论的标的、观点、待办、结论 → 摘要写 PG，向量写 Milvus，同步更新工作记忆
- 新会话开始时，根据用户输入自动检索相关历史会话摘要注入上下文
- 前端会话列表展示每条会话的自动生成标题与摘要

### 4.3 分析卡片（cards → PostgreSQL + Milvus）
每次产出分析结论，orchestrator 自动生成结构化卡片：

```python
class AnalysisCard(BaseModel):
    id: str
    symbol: str | None          # 标的
    title: str
    view: str                   # 观点（看多/看空/中性/关注）
    evidence: list[str]         # 依据（必须含 source + data_asof）
    confidence: float           # 0-1 置信度
    created_by: str             # 产出的角色
    created_at: datetime
    expires_at: datetime        # 时效（默认 T+5 交易日）
    review_result: dict | None  # 到期回检结果
```

- 卡片结构化字段入 PG，文本向量入 Milvus
- **到期回检**（定时任务驱动）：卡片到期后，自动拉取该标的实际走势，计算观点命中率，写入 `review_result`
- **角色成长**：按角色统计卡片命中率 → 生成周度《进化报告》→ 前端"成长面板"展示

### 4.4 知识图谱（graph → Neo4j）
- 节点标签：Company、Industry、Person、Event、Concept；关系类型：BELONGS_TO、SUPPLIES、HOLDS、RELATED_EVENT、MENTIONED_IN 等
- 初始化时创建唯一约束（name+label），写入一律 MERGE 防重复
- 写入时机：会话总结流水线 + 分析卡片生成 + 知识库文档入库时自动抽取实体关系
- **前端必须可视化展示**：力导向图，节点按标签着色，**边上显示关系类型文字**，点击节点展开 1 度关系，支持按实体搜索、按关系类型过滤、两个实体间路径高亮（见 8.2 P4）

### 4.5 混合检索（retriever）
查询时三路并行后融合排序：
1. 向量相似（Milvus，embedding 走 OpenAI 兼容接口，.env 可配）
2. 关键词（PostgreSQL `tsvector` 全文检索）
3. 图谱扩展（Neo4j 命中实体 → Cypher 带出 1 度关联）
融合时叠加**时间衰减**（金融信息时效敏感），结果强制携带来源与时间戳。

### 4.6 输出可信度（与 guardrails 联动）
- LLM 回复中的每个数字必须在当轮 `ToolResult.data` 中存在，否则拦截
- 每条事实性陈述要求带 `[来源, 截至日期]`，前端渲染为引用徽章
- 模型不知道时必须说"未查询到"，prompt 层强制"先查再答"

### 4.7 知识库自动入库流水线（knowledge/ingest.py，硬性要求）

**原则：任何进入平台的信息都自动沉淀，零人工操作。**

入库来源与时机：
| 来源 | 触发方式 | 处理 |
|---|---|---|
| RSS 新闻 | 定时 job 每小时抓取 | 去重→清洗→切分→embed→Milvus；抽取实体→Neo4j |
| 交易所公告 | 定时 job + 自选股事件触发 | 同上，并关联对应 Company 节点 |
| 研报/文档 | 用户上传（拖拽） | 解析（pdf/md/txt）→切分→embed→Milvus；实体→Neo4j |
| 会话内容 | 会话结束自动总结 | 摘要→PG+Milvus；实体关系→Neo4j |
| 分析卡片 | 结论产出即入库 | PG+Milvus，关联标的节点 |
| 工具返回的重要数据 | 标记 `persist: true` 的 ToolResult | 摘要入 Milvus |

流水线要求：
- **去重**：内容 hash（PG 唯一索引），重复内容跳过
- **元数据强制**：每条知识必须带 source、data_asof、ingested_at、关联 symbols
- **失败重试队列**：失败任务入 PG 队列表，指数退避重试，死信可见
- **入库监控**：统计各来源入库量、最近入库时间、失败数 → 前端"记忆-知识库"页与新鲜度面板展示（见 7.4、8.2）

---

## 5. 定时任务系统（scheduler）

APScheduler，**jobstore 持久化到 PostgreSQL**，重启不丢；时区从 .env 读取。

### 5.1 内置任务（builtin_jobs.py）
| 任务 | 默认 cron | 动作 |
|---|---|---|
| 开盘前简报 | 工作日 08:30 | 策略经理汇总隔夜要闻+自选股异动 → 推送会话 |
| 收盘复盘 | 工作日 15:30 | 各角色对自选股逐一复盘 → 生成卡片 |
| 盯盘告警 | 交易时段每 15min | 舆情监控员检查异动，命中规则则主动推送 |
| 卡片回检 | 每日 18:00 | 到期卡片回检，更新命中率 |
| 新闻抓取入库 | 每小时 | rss_news 抓取 → 自动入库流水线 |
| 数据新鲜度巡检 | 每 30min | 调用各数据插件 freshness()，更新状态表，过期告警（见 7.4） |
| 因子评估 | 每交易日 17:00 | 因子库重算 IC/ICIR/分层（数据可用时） |
| 周度进化报告 | 周五 20:00 | 汇总角色命中率，生成进化报告 |

### 5.2 管理能力
- 前端"任务"页：列表（名称/cron 表达式/下次执行/上次执行状态）、启停开关、立即执行、执行日志查看
- 用户可自定义任务：cron 表达式 + 绑定的角色/提示词
- job 产出统一走风控门禁后才推送给用户

---

## 6. CLI 与进程管理（alphaflow.py）—— 前后端一条命令统管

```bash
uv run alphaflow start      # 同时后台启动后端 API 与前端服务，各占一个 PID 文件，不占终端
uv run alphaflow stop       # 前后端一起优雅停止
uv run alphaflow restart    # 前后端一起重启
uv run alphaflow status     # 前后端分别显示：进程状态/PID/端口/运行时长 + 外部依赖（PG/Milvus/Neo4j）连通性
uv run alphaflow logs [-f] [api|web]  # 查看/跟踪日志，可按服务过滤
uv run alphaflow dev        # 开发模式：API 与 Vite dev server 前台启动（仅此模式允许占终端）
```

硬性要求：
- `start` 一条命令拉起**两个**服务：后端 uvicorn、前端（生产模式 = 构建产物由后端托管静态文件，或由 CLI 启动独立静态服务；二选一但必须在 status 中体现）。禁止"启动后端后还要手动另开前端"
- PID 文件：`data/alphaflow-api.pid`、`data/alphaflow-web.pid`；stop 时两个都处理，含孤儿进程清理
- start 前检测：端口占用、已有 PID、外部依赖连通性（PG/Milvus/Neo4j），任一失败给出明确提示并退出非零
- restart 必须先确认旧进程完全退出再启动新进程
- 日志按服务分文件（data/logs/api.log、web.log、agent.log、scheduler.log、risk_gate.log），按天轮转

### .env.example 必须包含的配置组

```bash
# 模型（OpenAI 兼容）
ALPHAFLOW_LLM_BASE_URL=http://127.0.0.1:8000/v1
ALPHAFLOW_LLM_API_KEY=EMPTY
ALPHAFLOW_LLM_MODEL=Qwen/Qwen3-27B
ALPHAFLOW_EMBED_MODEL=bge-m3
ALPHAFLOW_MAX_ITERATIONS=30
# 服务
ALPHAFLOW_HOST=127.0.0.1
ALPHAFLOW_PORT=9100
ALPHAFLOW_WEB_PORT=9101
# 外部存储（必填，启动校验连通性）
ALPHAFLOW_DATABASE_URL=postgresql+asyncpg://alphaflow:alphaflow@127.0.0.1:5432/alphaflow
ALPHAFLOW_MILVUS_URI=http://127.0.0.1:19530
ALPHAFLOW_MILVUS_COLLECTION=alphaflow_knowledge
ALPHAFLOW_NEO4J_URI=bolt://127.0.0.1:7687
ALPHAFLOW_NEO4J_USER=neo4j
ALPHAFLOW_NEO4J_PASSWORD=
# 记忆开关
ALPHAFLOW_MEMORY_EPISODIC=true
ALPHAFLOW_MEMORY_CARDS=true
ALPHAFLOW_CARD_EXPIRE_DAYS=5
ALPHAFLOW_KNOWLEDGE_AUTO_INGEST=true
# 定时任务
ALPHAFLOW_SCHEDULER_ENABLED=true
ALPHAFLOW_TIMEZONE=Asia/Shanghai
# 数据新鲜度阈值（分钟，超过则告警/风控拦截）
ALPHAFLOW_FRESHNESS_QUOTE_MIN=15
ALPHAFLOW_FRESHNESS_NEWS_MIN=120
# 风控
ALPHAFLOW_RISK_GATE_ENABLED=true
ALPHAFLOW_NUMBER_CHECK_ENABLED=true
# 插件配置占位（示例）
TUSHARE_TOKEN=
QLIB_DATA_DIR=
```

---

## 7. 研究验证体系（让用户能判断"靠不靠谱"）

平台必须让用户在界面上直接回答四个问题：选股是否合理？因子是否合理？有没有回测？数据新不新？

### 7.1 选股合理性 —— 证据链（SelectionCase）
策略经理输出任何选股/关注结论时，强制生成 SelectionCase（PG 表）：
```python
class SelectionCase(BaseModel):
    id: str
    symbol: str
    stance: str                 # 关注/回避/观察
    thesis: str                 # 核心逻辑
    evidence_card_ids: list[str]   # 关联分析卡片（至少 1 条，风控门禁强制）
    factor_ids: list[str]          # 支撑的量化因子（可空）
    backtest_id: str | None        # 关联回测（可空，但为空时 UI 明示"未回测"）
    risks: list[str]
    data_asof: datetime
    created_by: str
    review_result: dict | None     # 到期回检
```
前端详情抽屉按"结论 → 逻辑 → 证据卡片 → 因子 → 回测 → 风险"逐层展开，缺哪一环哪一环标灰注明缺失。

### 7.2 因子合理性 —— 因子库（factors）
- PG 表：factor（名称/类别/公式或代码/股票池/频率/状态）+ factor_evaluation（日期区间/IC/ICIR/IC 胜率/分层年化/多空夏普/换手率）
- 量化研究员角色产出因子结论时必须引用 factor_evaluation 记录，无评估数据的因子结论会被风控打回
- 因子评估由定时任务驱动（数据经 qlib_bridge 注入，未接入前支持手动导入评估结果）
- 前端因子页：列表（名称/类别/最新 IC/ICIR/状态徽章"有效/衰减/未评估"）+ 详情（IC 时序折线、分层收益柱状图、评估历史表）

### 7.3 回测结果 —— 回测中心（backtests）
- PG 表：backtest（名称/策略描述/参数 JSON/区间/股票池/关联因子）+ backtest_result（年化收益/夏普/最大回撤/胜率/盈亏比/换手）+ backtest_equity（净值曲线序列）+ backtest_trade（成交明细）
- 本期交付：完整数据模型 + 结果导入接口（qlib 引擎接入前可导入外部回测结果）+ 全部前端页面；引擎本体按 plugins.spec 规格后续接 qlib_bridge
- 前端回测页：列表（名称/区间/年化/夏普/最大回撤徽章）+ 详情（净值曲线+回撤阴影图、指标表、月度收益热力表、成交明细、关联因子与选股案例）
- 任何策略类建议若无关联回测，前端在消息旁固定显示"未回测"灰色徽章

### 7.4 数据新鲜度 —— freshness 监控
- PG 表 data_source_status：source、category（quote/news/announcement/fundamental）、last_success_at、last_data_asof、阈值、status（fresh/stale/down）
- 每 30min 巡检 job 调用各插件 `freshness()` 更新；阈值见 .env（行情 15 分钟、资讯 120 分钟）
- **与风控联动**：分析引用的数据超过阈值 → 输出强制带"数据可能过期"警示条
- 前端：Dashboard 顶部新鲜度状态条（各源绿/黄/红点 + 最近更新时间），插件页每张卡同步显示

---

---

## 8. UI 设计规格（Cursor 必须配合 impeccable skill 实现本章）

### 8.1 设计语言

金融终端气质：**深色、低饱和、暖调、数据密集但有呼吸感**。禁止使用亮蓝紫渐变、禁止高饱和背景、禁止默认 AI 生成的"紫色科技感"风格。

**色彩 tokens（Tailwind 扩展）**
```
bg-base      #121110   页面底（暖黑）
bg-panel     #1A1815   卡片/面板
bg-elevated  #232019   悬浮层/输入区
border-line  #2E2A23   分割线
text-primary #EDE8DF   主文字（暖白）
text-muted   #8A8378   次要文字
accent       #C9A86A   主强调（暗金，用于按钮/激活态/标题点缀）
accent-dim   #6B5B3E
up           #C2453A   涨（中国习惯红涨）
down         #3E7A5E   跌（绿跌）
warn         #C98A2D
info         #5E7A8A
fresh        #3E7A5E   数据新鲜指示（绿）
stale        #C98A2D   数据过期（黄）
down-source  #C2453A   数据源不可用（红）
```

**字体与排版**
- 中文 UI 字体：系统字体栈（PingFang / Microsoft YaHei / Noto Sans SC）
- 数字一律等宽：font-mono（JetBrains Mono / IBM Plex Mono），价格、涨跌幅、指标右对齐
- 标题层级：页面标题 18px/600，卡片标题 13px/600 大写字距 +0.05em，正文 14px

**组件基调**
- 卡片：bg-panel + 1px border-line + 圆角 8px，无阴影或极淡阴影；hover 时 border 变 accent-dim
- 按钮：主按钮 accent 底 + 深字；次按钮透明 + border-line
- 表格：斑马纹极弱（bg-panel/bg-base 交替），行高 40px，数字列等宽右对齐，涨跌用 up/down 着色
- 徽章：来源引用、置信度、角色标签、新鲜度、回测状态一律小号圆角徽章；置信度用 accent→warn 刻度
- 图表库：ECharts（净值曲线、IC 时序、分层柱状、月度热力），配色沿用 tokens，网格线用 border-line
- 布局：左侧 240px 导航栏（收起态 64px）+ 顶栏 56px（内含全局数据新鲜度状态条）+ 宽屏内容区

### 8.2 页面清单与布局

**P1 工作台 Dashboard（/）**
- 顶栏下方固定**数据新鲜度状态条**：行情/资讯/公告/基本面各源的绿黄红点 + "更新于 X 分钟前"，过期源点击可跳转插件页
- 一行 4 张概览卡：今日简报状态 / 自选股异动数 / 待回检卡片数 / 运行中的定时任务
- 左列（2/3）：自选股看板表格（代码、名称、最新价、涨跌幅、信号徽章），点击行 → 发起分析会话；下方"最近选股案例"（带证据链完整度指示）
- 右列（1/3）：「今日主动消息」时间线（未读高亮）+「最近进化报告」摘要卡

**P2 会话 Chat（/chat）**
- 三栏：会话历史列表（280px，持久化、可搜索、显示自动标题+摘要，可选中继续）｜ 对话区 ｜ 可折叠右侧栏「本轮痕迹」
- **流式渲染**：token 级打字机平滑输出（见 2.5）；角色切换为分隔块；中断/重新生成按钮
- 消息按角色渲染：角色头像+角色名+角色色条（策略经理 accent 金、风控官 up 红、量化研究员 info 蓝灰等固定配色）
- 工具调用为可折叠卡片：工具名、参数摘要、状态、耗时；风控拦截显示醒目警示条
- 事实引用渲染为来源徽章（hover 显示 dataset + data_asof）；**过期数据的消息顶部固定黄色"数据可能过期"警示条**；策略类建议旁固定显示回测状态徽章（已回测绿/未回测灰）
- 选股结论消息附"查看证据链"按钮 → 打开 SelectionCase 详情抽屉（见 7.1）
- 右侧「本轮痕迹」：执行计划步骤清单（逐步打勾）、生成的分析卡片、写入知识库/记忆的条目
- 输入框：支持 @角色 指定发言、#标的 快捷关联自选股

**P3 角色 Roles（/roles）**
- 卡片网格：7 个内置角色置顶（带"内置"标），下方用户自建角色
- 卡片：角色名、职责一句话、本月命中率（卡片回检统计）、状态开关
- 编辑页：system prompt 编辑器、模型覆盖、工具权限勾选、可调度角色、迭代上限；支持"基于此角色创建副本"

**P4 记忆与知识库 Memory（/memory）— 五个 Tab**
- **分析卡片**：表格（标的/观点/置信度/产出角色/时效/回检结果），命中卡片显示命中徽章
- **知识图谱**：Neo4j 力导向图可视化——节点按标签着色（Company/Industry/Person/Event/Concept 五色），**边上有关系类型文字标签**，左侧搜索实体，点击节点展开 1 度关系，可按关系类型过滤，可选两个实体高亮最短路径；右下角显示图谱统计（节点数/关系数）
- **知识库**：自动入库监控——各来源（RSS/公告/研报上传/会话总结/卡片）的入库量、最近入库时间、失败数；文档列表（标题/来源/入库时间/关联标的）；拖拽上传研报的入口
- **情景记忆**：会话摘要列表（时间倒序，可删除）
- **成长面板**：各角色命中率折线 + 周度进化报告列表 + 角色能力雷达图（按标的类型/行业维度）

**P5 研究验证 Research（/research）— 三个 Tab（第 7 章的界面承载）**
- **选股案例**：SelectionCase 列表（标的/立场/核心逻辑/证据链完整度进度环/回测状态徽章/回检结果），点击开详情抽屉（结论→逻辑→证据卡片→因子→回测→风险 逐层展开，缺失环节标灰注明）
- **因子库**：因子列表（名称/类别/最新 IC/ICIR/状态徽章 有效/衰减/未评估）；详情页：IC 时序折线、分层收益柱状图、多空净值、评估历史表、关联选股案例
- **回测中心**：回测列表（名称/区间/年化/夏普/最大回撤）；详情页：净值曲线+回撤阴影图、指标表、月度收益热力表、成交明细表、关联因子与选股案例；提供"导入回测结果"入口

**P6 插件 Plugins（/plugins）**
- 按分类（数据/资讯/计算/执行/通知）分组的卡片列表
- 每张卡：名称、状态徽章（active/stub/planned）、所需 .env 配置（缺失项红字）、健康检查按钮与结果、**新鲜度指示（最近成功更新/数据截至）**

**P7 任务 Jobs（/jobs）**
- 表格：任务名、cron、下次执行、上次状态、启用开关、操作（立即执行/日志）
- 「新建任务」抽屉：cron 表达式（带常用预设：开盘前/收盘后/每小时）、绑定角色、提示词

**P8 设置 Settings（/settings）**
- 分组表单：模型接入（含"测试连接"）、**外部存储连接（PG/Milvus/Neo4j，各带连通性测试按钮）**、记忆开关、新鲜度阈值、风控开关、时区

### 8.3 给 Cursor 的 UI 执行要求
- 使用 impeccable skill 生成全部界面；将 8.1 的 tokens 与组件基调作为设计约束传入
- 先实现设计系统（tokens、Button/Card/Table/Badge/Banner/Drawer/Chart 基础组件），再实现页面
- 所有数字等宽右对齐；涨跌红涨绿跌；禁止紫蓝渐变
- 暗色为唯一主题，不做亮色系
- 对话页流式体验按 2.5 验收场景自测

---

## 9. 里程碑（M0–M7，全部必做，顺序执行）

每个里程碑完成标准 = 验收条件全部通过。发现任何一步被跳过或偷工，重做该里程碑。

### M0 — 工程脚手架与外部依赖
- uv init、pyproject 依赖：fastapi, uvicorn, pydantic, pydantic-settings, sqlalchemy[asyncio], asyncpg, alembic, apscheduler, pymilvus, neo4j, httpx, openai, pyyaml, echarts(前端)
- .env.example 全量配置项；config.py 启动校验（缺失必填项报清晰错误）
- 外部依赖接入：PostgreSQL/Milvus/Neo4j 均为用户自备的外部服务，地址与凭据从 .env 读取；**平台不安装、不启停任何依赖**，启动时逐项连通性检查，未配置/不可达时输出指向具体 .env 配置项的明确错误
- storage 层：PG 引擎+Alembic 初始迁移、Milvus collection 初始化、Neo4j 约束初始化；初始化幂等，重复启动不产生副作用
- alphaflow.py CLI：**一条命令统管前后端**的 start/stop/restart/status/logs（第 6 章全部硬性要求）
- FastAPI `/api/health` 返回配置摘要+三外部依赖连通状态；React Vite 工程 + Tailwind + 设计 tokens
- **验收**：填好 .env 后 `uv run alphaflow start` 一条命令前后端都在跑；status 同时显示 api/web 进程与 PG/Milvus/Neo4j 连通性；stop 后无残留进程；把任一依赖配置清空再启动，必须报出指向该配置项的明确错误

### M1 — 模型接入与 Agent 循环
- model_provider.py（OpenAI 兼容、**streaming 调用**、连接本地 vLLM、失败友好报错）
- agent_loop.py：规划-执行模式、工具结果摘要化、循环检测、迭代上限结构化收尾
- stream.py 事件协议 + 最小会话 WS 接口（单角色 token 级流式）
- **验收**：能完成一次"规划→调工具→汇总"的完整循环且全程流式输出；人为构造死循环被循环检测拦截

### M2 — 会话持久化与前端骨架
- 会话/消息落 PG；会话历史 API；自动生成会话标题
- 前端设计系统组件 + 导航 + Chat 页三栏布局；**打字机平滑流式渲染、中断/重新生成、断线重连**
- **验收**：刷新后会话历史保留可继续对话；流式输出平滑连贯无猛跳

### M3 — 七内置角色与编排
- agents/*.yaml 七个角色 + prompts；热加载
- orchestrator.py：任务拆解、角色调度、子任务上下文隔离、多角色流式事件按序输出
- guardrails.py：数字校验、数据时效检查、证据链检查、风险措辞拦截；风控官门禁（VETO 打回）
- 前端 Roles 页 + 角色化消息渲染 + 本轮痕迹侧栏
- **验收**："分析一下某某股票"可观察到完整多角色链路；编造数字/证据链缺失两个场景均被拦截

### M4 — 记忆/RAG/图谱/知识库自动入库
- 工作记忆、情景记忆自动总结、分析卡片（PG+Milvus）、Neo4j 图谱读写、三路混合检索（Milvus + PG tsvector + Neo4j + 时间衰减）
- **知识库自动入库流水线**：RSS/公告/研报上传/会话总结/卡片五个来源全部自动入库；去重、元数据强制、失败重试队列、入库监控统计
- 前端 Memory 页五个 Tab（含知识图谱可视化：边显示关系文字、展开/过滤/路径高亮；知识库入库监控）
- **验收**：对话结束后摘要+卡片自动入库；上传一份研报后能在知识库看到条目且实体进图谱；图谱页面可见节点与带文字的关系边；新会话能检索到历史卡片

### M5 — 定时任务与主动推送
- scheduler（PG jobstore）+ 8 个内置 job（含新鲜度巡检、因子评估）；job 产出过风控门禁后推送
- 前端 Jobs 页 + Dashboard 主动消息时间线
- **验收**：测试 job（每分钟）能在 Dashboard 看到主动推送；重启服务 job 不丢

### M6 — 插件层与打磨
- plugins/base.py 契约（含 freshness()）+ registry + tech_indicators/factor_toolkit 指标计算/notifier 实现 + 其余 stub
- plugins.spec/PLUGIN_REGISTRY.md 与全部 specs/*.md
- 前端 Plugins 页（含新鲜度显示）、Dashboard 新鲜度状态条
- **验收**：插件页展示清单/配置缺失/新鲜度；技术指标工具在会话中可调用并返回 ToolResult 三要素

### M7 — 研究验证体系
- SelectionCase / factors / backtests / data_source_status 全部 PG 模型与 API（第 7 章）
- 证据链强制（风控门禁第 3 条生效）；因子评估 job 与手动导入；回测结果导入接口
- 前端 Research 页三个 Tab：选股案例（证据链抽屉）、因子库（IC 时序/分层图）、回测中心（净值曲线/回撤/月度热力/成交明细）
- **验收**：会话中产生选股结论后能在 Research 页看到案例与完整证据链；导入一条回测结果后详情页图表完整；无回测的策略建议带"未回测"徽章；数据过期时消息带黄色警示条

---

## 10. Cursor 会话模板（每个里程碑新开一个会话，直接粘贴）

**通用前缀（每次会话开头粘贴）**
```
阅读项目根目录下的 AlphaFlow_cursor_plan.md，它是本项目的完整实施蓝图，禁止偏离。
硬性约定：uv 管理依赖、.env 配置、前后端目录名为 server/ 和 web/（禁止 frontend/backend）、
一条 CLI 命令统管前后端进程、对话 token 级流式、知识库全自动入库、不做 MVP 裁剪。
不使用 Docker；PostgreSQL/Milvus/Neo4j 是我自备的外部服务，地址与凭据已在 .env 中提供，
平台只连接和做结构初始化，禁止安装、启停或内嵌任何存储依赖。
UI 必须使用 impeccable skill，遵循第 8 章设计规格。
完成当前里程碑后输出：改动文件清单 + 验收条件逐条自测结果。
```

**M0 会话**
```
【目标】完成里程碑 M0：工程脚手架与外部依赖。
按 plan 第 1/6 章建目录、实现前后端统管 CLI、配齐 .env；storage 层接 PostgreSQL/Milvus/Neo4j
并做启动连通性检查；前端建 Vite+TS+Tailwind 工程并写入 8.1 的设计 tokens。
验收：uv run alphaflow start 一条命令拉起前后端，status 显示双进程+三依赖连通，stop 无残留。
```

**M1 会话**
```
【目标】完成里程碑 M1：模型接入与 Agent 循环。
按 plan 2.3/2.5 实现规划-执行式循环、工具结果摘要化、循环检测、迭代上限收尾；
模型走 streaming，定义 stream.py 事件协议，WS 单角色 token 级流式跑通。
```

**M2 会话**
```
【目标】完成里程碑 M2：会话持久化与前端骨架。
会话/消息落 PostgreSQL、历史会话 API 与自动标题；用 impeccable skill 实现导航与 Chat 页
三栏布局（plan 8.2 P2），重点做 2.5 的流式渲染：打字机平滑、中断/重新生成、断线重连。
```

**M3 会话**
```
【目标】完成里程碑 M3：七内置角色与编排。
按 plan 2.1 建 agents/*.yaml 与 prompts，2.2 实现编排与风控门禁（数字校验/时效检查/证据链检查/
措辞拦截/VETO 打回，代码强制），多角色流式按序输出；前端 Roles 页与角色化消息渲染。
必须演示编造数字与证据链缺失两个拦截场景。
```

**M4 会话**
```
【目标】完成里程碑 M4：记忆/RAG/图谱/知识库自动入库。
按 plan 第 4 章：四层记忆（PG/Milvus/Neo4j）、分析卡片、混合检索（向量+tsvector+图谱+时间衰减）、
知识库自动入库流水线（RSS/公告/上传/会话/卡片五来源，去重+元数据+重试队列+监控）。
前端 Memory 页五个 Tab，知识图谱可视化必须显示带关系文字的边。
验收必须演示"对话→自动沉淀→新会话被检索到"与"上传研报→知识库+图谱可见"两个闭环。
```

**M5 会话**
```
【目标】完成里程碑 M5：定时任务与主动推送。
按 plan 第 5 章实现 APScheduler（PG jobstore）、8 个内置 job、主动消息推送（过风控门禁）、
Jobs 页与 Dashboard 时间线。重启不丢 job 必须实测。
```

**M6 会话**
```
【目标】完成里程碑 M6：插件层。
按 plan 第 3 章实现插件契约（含 freshness()）/注册表/tech_indicators/factor_toolkit 指标计算/
notifier 与其余 stub，写全 plugins.spec 文档；完成 Plugins 页与 Dashboard 新鲜度状态条。
```

**M7 会话**
```
【目标】完成里程碑 M7：研究验证体系。
按 plan 第 7 章实现 SelectionCase/因子库/回测中心/数据新鲜度四个模块的模型、API 与
Research 页三个 Tab（8.2 P5），打通风控证据链强制与数据过期警示。
验收按 M7 五条逐条自测。
```

---

## 11. 红线清单（Cursor 必须遵守）

1. 禁止以 MVP/简化为由删减任何模块；有疑问按 plan 字面执行
2. 禁止引入 requirements.txt / pip 安装指令；只用 uv
3. 禁止 frontend/backend 目录名；禁止硬编码配置；禁止把 PG/Milvus/Neo4j 连接信息写死
4. 禁止"只启动后端、前端手动另开"——start/stop/restart/status 必须一条命令统管前后端
5. 禁止降级存储：关系数据必须 PostgreSQL、向量必须 Milvus、图谱必须 Neo4j，禁止替换为 SQLite/Chroma/内存实现
6. 对话必须 token 级流式；禁止整段等待后一次性输出
7. 知识入库必须自动化（流水线+定时任务驱动），禁止只做"手动导入"
8. 禁止让 LLM 自由决定是否过风控——风控门禁是代码工作流
9. 所有金融数字输出必须能追溯到 ToolResult；UI 必须渲染来源、时间与新鲜度状态
10. 平台文案定位"研究辅助"，禁止出现荐股/承诺收益类措辞（包括示例数据）

---

## 附录 A — 外部服务接入与自检（地址与凭据由你在 .env 提供）

> PostgreSQL / Milvus / Neo4j 都是你自备的外部服务。平台只连接，不安装、不启停、不内嵌。
> 你只需在 `.env` 填好地址与凭据，平台启动时会逐项连接检查并完成结构初始化。

### A.1 对三个服务的要求

| 服务 | 版本要求 | 平台需要的权限 | 对应 .env 配置项 |
|---|---|---|---|
| PostgreSQL | ≥ 14 | 一个独立数据库 + 具备 **DDL 权限**的账号（Alembic 要建表/迁移） | `ALPHAFLOW_DATABASE_URL`（格式 `postgresql+asyncpg://user:pass@host:5432/dbname`） |
| Milvus | ≥ 2.4 | 可创建/读写 collection 的凭据（无鉴权部署则 TOKEN 留空） | `ALPHAFLOW_MILVUS_URI`（`http://host:19530`）、`ALPHAFLOW_MILVUS_TOKEN` |
| Neo4j | 5.x | 可写 + **schema 管理权限**（要创建唯一约束） | `ALPHAFLOW_NEO4J_URI`（`bolt://host:7687`）、`ALPHAFLOW_NEO4J_USER`、`ALPHAFLOW_NEO4J_PASSWORD` |

### A.2 平台启动时的行为（M0 实现要求）

1. 读取 .env，三项存储配置任一**为空** → 拒绝启动，错误信息指明缺哪个配置项
2. 逐项连接检查（PG 执行 `SELECT 1`、Milvus 建连列 collection、Neo4j 跑 `RETURN 1`），任一**不可达/鉴权失败** → 拒绝启动，错误信息指明是哪个服务、哪个配置项、底层错误原因
3. 全部通过后做**幂等结构初始化**：Alembic 迁移、Neo4j 唯一约束（IF NOT EXISTS）、Milvus collection（不存在才建）
4. `alphaflow status` 常驻展示三项依赖的连通状态与延迟

### A.3 填好 .env 后的自检清单

| 检查项 | 命令（替换成你的实际值） | 通过标准 |
|---|---|---|
| PostgreSQL | `psql "postgresql://user:pass@host:5432/alphaflow" -c "SELECT 1;"` | 返回 1 |
| Milvus | `python -c "from pymilvus import MilvusClient; c=MilvusClient(uri='http://host:19530', token='user:pass'); print(c.list_collections())"` | 正常输出列表 |
| Neo4j | `cypher-shell -a bolt://host:7687 -u neo4j -p '密码' "RETURN 1;"` | 返回 1 |
| 平台视角 | `uv run alphaflow status` | 三项依赖均显示连通 |

### A.4 注意

- 三个服务可以在同一台机器也可以分散在不同机器，平台无差别对待，全部按 .env 连接
- 凭据只存在于 `.env`，`.env` 必须加入 .gitignore，`.env.example` 中只允许出现空值占位
- 更换服务地址只需改 .env 并 `alphaflow restart`，结构初始化幂等，不会重复建表/建约束
