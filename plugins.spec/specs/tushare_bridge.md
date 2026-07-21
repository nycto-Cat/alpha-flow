# tushare_bridge

## 用途
A 股财报/基本面（Tushare Pro）。

## 状态
planned

## 工具
### query_indicators
- 入参: symbol
- 出参: ToolResult（本期回落 query_financials 演示）

## .env
- TUSHARE_TOKEN（必填，缺失红字）

## 限流与错误处理
- 需遵守 Tushare 积分频控；未实现前 healthcheck=False

## 新鲜度口径
- category=fundamental；无 token → status=down
