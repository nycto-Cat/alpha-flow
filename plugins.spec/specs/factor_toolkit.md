# factor_toolkit

## 用途
因子 IC / ICIR / 分层收益。计算逻辑本地实现；实盘因子经 qlib_bridge 注入。

## 状态
stub（接口 + 指标计算本期实现）

## 工具
- calc_ic(window)
- calc_icir(window, rolling)
- calc_layer_returns(layers, window)

## .env
- QLIB_DATA_DIR（实盘因子注入时需要）

## 限流与错误处理
- 演示序列本地生成；不抛除零（std 下限）

## 新鲜度口径
- category=compute
