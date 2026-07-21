# tech_indicators

## 用途
本地计算 MACD / KDJ / 布林 / 均线，无外部依赖。

## 状态
**active**

## 工具
### calc_ma(symbol, window=20)
### calc_macd(symbol, fast=12, slow=26, signal=9)
### calc_kdj(symbol, n=9)
### calc_bollinger(symbol, window=20, num_std=2)
均返回 ToolResult：summary / source=plugin.tech_indicators.* / data_asof

## .env
无

## 限流与错误处理
- 本地计算；K 线不足时 summary 说明 insufficient bars

## 新鲜度口径
- category=compute；随最近一次计算刷新 last_success_at
