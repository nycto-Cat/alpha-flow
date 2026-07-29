# 因子挖掘 float(None) 崩溃修复报告

## M1：定位

### 完整 Traceback（复现）

```
Traceback (most recent call last):
  File "<string>", line 7, in main
  File "O:\AlphaFlow\server\research\factor_mining.py", line 548, in _top_valid_factors
    ic = abs(float(ev.ic)) if ev is not None else 0.0
             ^^^^^^^^^^^^
TypeError: float() argument must be a string or a real number, not 'NoneType'
```

**复现命令**：
```powershell
uv run python -c "import asyncio; from server.research.factor_mining import _top_valid_factors; asyncio.run(_top_valid_factors(10))"
```

### None 来源归类

| 类别 | 描述 | 本案例 |
|------|------|--------|
| **B 类** | 评估指标为 NULL（`factor_evaluations.ic/icir` 为空） | **主因**：失败评估行 `meta.status=failed` 仍被 `_top_valid_factors` / `_builtin_benchmark_ic` 选中 |
| **C 类** | DB 行存在但列为 NULL | 同 B；模型注释已说明 failed run 存 `ic=NULL` |
| **A 类** | 表达式求值全 None/NaN | 次要路径；`evaluate_expression` 原先未在入口拦截低覆盖率 panel |

**触发链路**：`run_mining_job` → `mine_factor_candidates` → `_top_valid_factors` → 读取最近 `FactorEvaluation` → `ev.ic is None` → `float(None)` 崩溃。

---

## M2：修复点

| 文件 | 行号（约） | 修复 |
|------|-----------|------|
| `server/research/factor_mining.py` | 46–72 | 新增 `_finite_metric`、`_select_best_evaluation`：跳过 failed/NULL ic |
| `server/research/factor_mining.py` | 79–82 | `_builtin_benchmark_ic`：NULL ic 跳过 + warning |
| `server/research/factor_mining.py` | 548+ | `_top_valid_factors`：同上 |
| `server/research/factor_mining.py` | 318–340 | `evaluate_expression`：有效 factor 行占比 <50% → `ok=False` 跳过评估 |
| `server/research/factor_mining.py` | 1055–1075 | `ingest_if_passed`：split 指标 NULL 跳过写入，禁止 `float(x or 0)` |
| `server/research/factor_mining.py` | 1310+ | `run_mining_job`：per-factor try/except，`errors` 计数 |
| `server/research/factors.py` | 660–730, 795–830 | `evaluate_and_store` / toolkit ingest：ic/icir NULL 跳过 |
| `server/research/factor_weights.py` | 127–134 | `compute_base_weight`：ic/icir 双 NULL 守卫 |

---

## 既有 `or 0` 写法清查

| 位置 | 处置 |
|------|------|
| `factor_mining.py` `float(sp.get("ic") or 0)` | **已改** → NULL 跳过 + warning |
| `factors.py` evaluate/import 路径 `float(sp.get("ic") or 0)` | **已改** → NULL 跳过 |
| `factor_weights.py` `float(e.icir or 0.0)` | **已改** → 仅保留 ic/icir 均非 NULL 的 eval |
| `factors.py:307` `float(ic or 0.0)` | **保留**：合成展示 fallback，非评估入库链 |
| `factor_weights.py:151` `float(c.get("contrib") or 0.0)` | **保留**：会诊 card 排序，非 IC 指标 |
| `_metrics_from_ic_series` 空序列返回 0 | **保留**：仅内部中间值；入口已拦截空 panel |

---

## M3：回归验证

| 检查项 | 结果 |
|--------|------|
| `_top_valid_factors(10)` 不再崩溃 | ✅ 返回 5 条有效因子 |
| 非法表达式 `Ref($close,-5)/$close` | ✅ `ok=False`，挖掘任务继续 |
| `run_mining_job(max_candidates=2)` | ✅ `invalid=2, errors=0`，任务正常结束 |
| `run_reweight()` | ✅ processed=46，无连锁报错 |
| `uv run pytest` | ✅ 322 passed |

**测试**：`tests/test_factor_mining_null_guard.py`  
**冒烟脚本**：`scripts/smoke_factor_mining_null.py`

```powershell
uv run pytest tests/test_factor_mining_null_guard.py -q
uv run python scripts/smoke_factor_mining_null.py
```
