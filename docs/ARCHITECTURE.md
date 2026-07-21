# AlphaFlow Architecture

> 随里程碑补充。当前（M0）：CLI 统管前后端、外部存储连通性检查、设计 tokens。

```
web (Vite/React)  ←→  server (FastAPI)
                           │
              ┌────────────┼────────────┐
         PostgreSQL     Milvus       Neo4j
         (结构化)       (向量)       (图谱)
```

平台不安装、不启停外部存储；连接信息仅来自 `.env`。
