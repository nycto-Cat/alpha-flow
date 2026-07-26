# factor_toolkit

## 用途
因子 IC / ICIR / 分层收益 + **自主挖掘闭环**（mine → evaluate → rank）。
计算逻辑本地实现；**量价面板经 `qlib_bridge.query_dataset_features`**；另类因子经平台自有数据（新闻 KB / 公告 / 图谱 / 资金流）。

## 状态
**active**（IC/ICIR/分层 + 自主挖掘 + 复合打分 + 另类因子；量价经 qlib_bridge）

## 工具
- `calc_ic(window, instruments, factor_field)` — 内部调用 `query_dataset_features`
- `calc_icir(window, rolling, instruments, factor_field)`
- `calc_layer_returns(layers, window, instruments, factor_field)`
- `mine_factors(family, count, horizon)` — 生成候选表达式（反未来函数校验；含另类家族）
- `evaluate_factor(expression, start, end, universe)` — 训练60%/验证20%/测试20%；测试段 IC 才算数；支持 `Alt.*`
- `list_alt_families()` — 另类家族与模板（origin=`alt_data`）
- `seed_alt_factors()` — 写入因子目录
- `list_valid_factors(limit)` — 有效因子列表
- `rank_stocks_by_factor(factor_id, top_n, date)` — 全市场打分 TopN（选股入口）

## 另类因子家族（origin=`alt_data`）
- `sentiment_momentum` → `Alt.SentimentMomentum(N)`（新闻知识库情感分变化率）
- `announcement_shock` → `Alt.AnnouncementShock(N)`（巨潮/公告冲击密度）
- `graph_heat` → `Alt.GraphHeat(N)`（图谱/提及热度变化）
- `money_flow` → `Alt.MoneyFlow(N)`（sina 主力资金净流入占比）
- `flow_price_corr` → `Alt.FlowPriceCorr(N)`（capital_flows.pg 量价资金背离度；反向因子，按|IC|/|ICIR|）
- `net_inflow_ratio` → `Alt.NetInflowRatio(N)`（净流入÷成交额）
- `inflow_streak` → `Alt.InflowStreak(N)`（连续流入天数×日均净流入占比）
- `main_net_ratio` → `Alt.MainNetRatio(N)`（真实 main_net_inflow÷成交额；缺真实源则空）

## .env
- `QLIB_DATA_DIR`（真实 Qlib 面板时需要；否则使用 stub 面板）

## 限流与错误处理
- 数据集失败时回落本地演示序列，不抛除零（std 下限）
- 表达式含未来函数（如 `Ref($close,-1)`）时 `evaluate_factor` 直接拒绝
- 另类数据源 soft-fail（空序列 → IC 不达标，不中断管线）

## 新鲜度口径
- `category=compute`；`data_asof` 继承自 qlib_bridge 面板或另类构建时间
