# factor_toolkit

## 用途
因子 IC / ICIR / 分层收益。计算逻辑本地实现；**面板数据经 `qlib_bridge.query_dataset_features`** 注入（研究数据集，非实时行情）。

## 状态
stub（接口 + 指标计算；数据集未就绪时回落确定性序列）

## 工具
- `calc_ic(window, instruments, factor_field)` — 内部调用 `query_dataset_features`
- `calc_icir(window, rolling, instruments, factor_field)`
- `calc_layer_returns(layers, window, instruments, factor_field)`

## .env
- `QLIB_DATA_DIR`（真实 Qlib 面板时需要；否则使用 stub 面板）

## 限流与错误处理
- 数据集失败时回落本地演示序列，不抛除零（std 下限）

## 新鲜度口径
- `category=compute`；`data_asof` 继承自 qlib_bridge 面板
