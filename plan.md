# Plan — AlphaFlow Cursor 实施计划文档

## 任务
为用户的新项目 AlphaFlow（金融炒股多角色 Agent 平台）生成一份可直接交给 Cursor 生成代码的完整 plan 文档。

## 需求要点（来自用户）
- 目录 AlphaFlow，专属金融 agent 平台
- 6 个内置角色：数据分析师、基本面研究员、技术分析师、舆情监控员、风控官、策略经理
- 插件/工具层：本期只做清单与需求规格，不实现
- 其余架构参考 xgent：.env 配置、uv 管理、统一 CLI + PID 进程管理、会话历史
- UI 由我设计，Cursor 用 impeccable skill 实现
- 记忆/RAG 要求更高（分析卡片、图库、复盘回检、自动总结入库）
- 必须有定时工具（cron）

## 阶段
- Stage 1：撰写主文档（架构、角色、插件规格、记忆/RAG、定时任务、CLI、UI 设计规格、里程碑 M0-M6 + Cursor 会话模板）→ /mnt/agents/output/AlphaFlow_cursor_plan.md
- Stage 2：校验完整性，交付
