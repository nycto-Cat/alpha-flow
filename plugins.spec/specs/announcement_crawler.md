# announcement_crawler

## 用途
巨潮资讯官方公告查询、披露预约、PDF 自动入库（知识库 + 图谱）。

## 状态
**active**

## 工具
- `query_announcements(symbol, days=30, category=None)` — 巨潮首选；失败降级新浪公司公告页
- `query_disclosure_schedule(symbol)` — 巨潮业绩预告 + 东财预约披露（`stock_yysj_em`）
- `fetch_announcement_pdf(url, symbol?, title?)` — 下载 PDF → 解析/切分/Milvus/图谱；`source=cninfo.{公告ID}`

## 分类过滤
年报 / 半年报 / 季报 / 业绩预告 / 重大事项 / 分红（映射巨潮 `category_*_szsh`）

## 数据依赖
- PG：`stock_org_map`（secCode→orgId 缓存）
- 巨潮：`topSearch` + `hisAnnouncement/query`（httpx，无 akshare）

## 内置 Job
- **公告抓取** `builtin_announcement_ingest`：每日 17:30，自选+持仓批量查询并入库；重大分类推送舆情监控员

## 新鲜度口径
- category=`announcement`
