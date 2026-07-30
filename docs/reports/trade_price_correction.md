# 模拟盘「修正成交价」实现说明（已废止）

> **已废止**：逐笔改成交价会导致买卖交错时成本结转错乱。请使用 [state_correction.md](./state_correction.md)（状态修正：持仓成本 / 现金，成交记录不可变）。

---

| 数据 | 策略 |
|------|------|
| **账户现金 / 持仓 / 总资产 / 累计收益** | 修正提交后 `rebuild_account_ledger()` 在同一事务内重放全部成交；前端 `refresh()` 立即拉 `/api/paper/account` 与持仓，**实时可见**。 |
| **日终净值曲线 `trade_account_daily`** | 从该笔 `trade_date` 起的快照行 `meta.nav_stale=true`（`stale_reason=trade_price_correction`）；**不**在修正事务内全量重算历史。提交成功后调用 `settle_daily(as_of=today)` 刷新**当日**快照。历史 stale 行由既有 15:45 结算任务或手动 `POST /api/paper/settle` 按需重算。 |
| **胜率 / 盈亏比等绩效** | 若来自成交列表实时聚合则自动反映；若来自 EOD 快照则随 stale 重算后更新。本仓库 paper 累计收益以账户实时汇总为主。 |

## 核心事务

1. 校验 trade / 新价 / 理由 / 幂等键  
2. 更新 `trade_records` 价与费用  
3. `rebuild_account_ledger` → 现金 + 加权持仓  
4. 现金 &lt; 0 → 回滚并 `insufficient_cash`  
5. 追加 `trade_price_corrections`（只 INSERT）  
6. 标记 EOD stale → commit → `settle_daily(today)`

## 验证场景（M5）

- **A** 持有中改低买入价：现金增加、均价下降、审计一行  
- **B** 改贵致现金为负：拒绝  
- **C** 已平仓：响应含 warnings，弹窗警示  
- **D** 同票两笔买入：replay 加权均价正确  
- **幂等**：相同 `idempotency_key` 不重复审计行  

单测：`tests/test_trade_price_correction.py`
