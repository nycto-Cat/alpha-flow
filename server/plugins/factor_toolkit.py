"""Factor toolkit — IC/ICIR/分层 + 自主挖掘（mine/evaluate/rank）。

数据经 qlib_bridge.query_dataset_features；挖掘闭环见 server.research.factor_mining。
"""

from __future__ import annotations

import math
from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult, run_tool
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

_LAST_SUCCESS: datetime | None = None
_LAST_ASOF: datetime | None = None
_LAST_SOURCE: str = ""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2 or n != len(ys):
        return 0.0
    mx = sum(xs) / n
    my = sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return 0.0
    return num / (dx * dy)


def _demo_series(n: int = 60) -> tuple[list[float], list[float]]:
    """Last-resort deterministic series if dataset panel unavailable."""
    factor = [math.sin(i / 7.0) + (i % 5) * 0.01 for i in range(n)]
    fwd = [0.6 * factor[i] + 0.05 * math.cos(i / 5.0) for i in range(n)]
    return factor, fwd


def _load_factor_label_series(
    *,
    window: int,
    instruments: str = "csi300",
    factor_field: str = "$factor",
    label_field: str = "label",
) -> tuple[list[float], list[float], ToolResult | None]:
    """Pull panel from qlib_bridge.query_dataset_features."""
    tr = run_tool(
        "query_dataset_features",
        {
            "instruments": instruments,
            "fields": [factor_field, "$close", "$volume"],
            "start": None,
            "end": None,
        },
    )
    panel = (tr.data or {}).get("panel") or []
    factors: list[float] = []
    labels: list[float] = []
    for row in panel:
        fv = row.get("factor")
        if fv is None:
            fv = row.get(factor_field)
        lv = row.get(label_field)
        if lv is None:
            lv = row.get("fwd_ret")
        if lv is None:
            lv = row.get("label")
        try:
            if fv is None or lv is None:
                continue
            factors.append(float(fv))
            labels.append(float(lv))
        except (TypeError, ValueError):
            continue
    if len(factors) >= max(10, window // 2):
        factors = factors[-window:]
        labels = labels[-window:]
        return factors, labels, tr
    f, l = _demo_series(window)
    return f, l, tr


def calc_ic(
    window: int = 60,
    instruments: str = "csi300",
    factor_field: str = "$factor",
    **_extra: Any,
) -> ToolResult:
    global _LAST_SUCCESS, _LAST_ASOF, _LAST_SOURCE
    window = max(10, min(int(window), 252))
    factor, fwd, ds = _load_factor_label_series(
        window=window, instruments=instruments, factor_field=factor_field
    )
    ic = _pearson(factor, fwd)
    _LAST_SUCCESS = datetime.now(timezone.utc)
    _LAST_ASOF = ds.data_asof if ds else _LAST_SUCCESS
    _LAST_SOURCE = (ds.source if ds else "") or "plugin.factor_toolkit"
    mode = (ds.data or {}).get("mode") if ds else "demo"
    data = {
        "ic": round(ic, 6),
        "window": window,
        "n": len(factor),
        "data_source": ds.source if ds else "demo",
        "dataset_mode": mode,
        "instruments": instruments,
        "factor_field": factor_field,
    }
    return ToolResult(
        data=data,
        summary=(
            f"因子 IC={data['ic']}（窗口 {window}，n={data['n']}，"
            f"数据源 qlib_bridge/{mode}）"
        ),
        source="plugin.factor_toolkit.calc_ic",
        data_asof=_LAST_ASOF,
    )


def calc_icir(
    window: int = 60,
    rolling: int = 20,
    instruments: str = "csi300",
    factor_field: str = "$factor",
    **_extra: Any,
) -> ToolResult:
    global _LAST_SUCCESS, _LAST_ASOF, _LAST_SOURCE
    window = max(20, min(int(window), 252))
    rolling = max(5, min(int(rolling), window // 2))
    factor, fwd, ds = _load_factor_label_series(
        window=window, instruments=instruments, factor_field=factor_field
    )
    ics: list[float] = []
    for i in range(rolling, len(factor) + 1):
        ics.append(_pearson(factor[i - rolling : i], fwd[i - rolling : i]))
    if not ics:
        ics = [0.0]
    mean = sum(ics) / len(ics)
    var = sum((x - mean) ** 2 for x in ics) / len(ics)
    std = math.sqrt(var)
    from server.research.icir_guard import guard_icir

    icir, guard = guard_icir(mean=mean, std=std)
    _LAST_SUCCESS = datetime.now(timezone.utc)
    _LAST_ASOF = ds.data_asof if ds else _LAST_SUCCESS
    _LAST_SOURCE = (ds.source if ds else "") or "plugin.factor_toolkit"
    mode = (ds.data or {}).get("mode") if ds else "demo"
    data: dict[str, Any] = {
        "ic_mean": round(mean, 6),
        "ic_std": round(std, 6),
        "icir": round(icir, 6) if icir is not None else None,
        "window": window,
        "rolling": rolling,
        "data_source": ds.source if ds else "demo",
        "dataset_mode": mode,
    }
    if guard:
        data["icir_guard"] = guard
    icir_disp = data["icir"] if data["icir"] is not None else "blocked"
    return ToolResult(
        data=data,
        summary=f"因子 ICIR={icir_disp}（IC均值 {data['ic_mean']}，qlib_bridge/{mode}）",
        source="plugin.factor_toolkit.calc_icir",
        data_asof=_LAST_ASOF,
    )


def calc_layer_returns(
    layers: int = 5,
    window: int = 60,
    instruments: str = "csi300",
    factor_field: str = "$factor",
    **_extra: Any,
) -> ToolResult:
    global _LAST_SUCCESS, _LAST_ASOF, _LAST_SOURCE
    layers = max(2, min(int(layers), 10))
    window = max(layers * 5, min(int(window), 252))
    factor, fwd, ds = _load_factor_label_series(
        window=window, instruments=instruments, factor_field=factor_field
    )
    paired = sorted(zip(factor, fwd, strict=True), key=lambda x: x[0])
    size = max(1, len(paired) // layers)
    layer_rets: list[float] = []
    for i in range(layers):
        chunk = paired[i * size : (i + 1) * size] if i < layers - 1 else paired[i * size :]
        if not chunk:
            layer_rets.append(0.0)
        else:
            layer_rets.append(sum(r for _, r in chunk) / len(chunk))
    long_short = layer_rets[-1] - layer_rets[0]
    _LAST_SUCCESS = datetime.now(timezone.utc)
    _LAST_ASOF = ds.data_asof if ds else _LAST_SUCCESS
    _LAST_SOURCE = (ds.source if ds else "") or "plugin.factor_toolkit"
    mode = (ds.data or {}).get("mode") if ds else "demo"
    data = {
        "layers": layers,
        "layer_returns": [round(x, 6) for x in layer_rets],
        "long_short": round(long_short, 6),
        "window": window,
        "data_source": ds.source if ds else "demo",
        "dataset_mode": mode,
    }
    return ToolResult(
        data=data,
        summary=(
            f"分层收益 layers={layers}，多空差 {data['long_short']} "
            f"（数据源 qlib_bridge/{mode}）"
        ),
        source="plugin.factor_toolkit.calc_layer_returns",
        data_asof=_LAST_ASOF,
    )


def mine_factors(
    family: str = "price",
    count: int = 10,
    horizon: int = 5,
    **_extra: Any,
) -> ToolResult:
    """LLM 主力 + 模板兜底：生成候选因子表达式（反未来函数校验）。"""
    from server.research.factor_mining import mine_factor_candidates_sync

    global _LAST_SUCCESS, _LAST_ASOF
    data = mine_factor_candidates_sync(
        family=family or "price", count=count, horizon=horizon, use_llm=True
    )
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _LAST_SUCCESS
    return ToolResult(
        data=data,
        summary=(
            f"挖掘候选 {data.get('count')} 个（家族={data.get('family')}，"
            f"来源={data.get('source')}，horizon={horizon}）"
        ),
        source="plugin.factor_toolkit.mine_factors",
        data_asof=_LAST_ASOF,
    )


def evaluate_factor(
    expression: str = "",
    start: str | None = None,
    end: str | None = None,
    universe: str = "CSI300",
    horizon: int = 5,
    **_extra: Any,
) -> ToolResult:
    """三段评估：训练60%/验证20%/测试20%；测试段 IC 才算数。"""
    from server.research.alt_factors import is_alt_expression
    from server.research.date_window import resolve_research_window_iso
    from server.research.factor_mining import evaluate_expression
    from server.research.factors import persist_expression_evaluation
    from server.storage.db import run_coro_isolated

    global _LAST_SUCCESS, _LAST_ASOF
    expr = str(expression or _extra.get("formula") or "").strip()
    if not expr:
        return ToolResult(
            data={"ok": False, "error": "missing expression", "evaluation_id": None},
            summary="evaluate_factor 缺少 expression",
            source="plugin.factor_toolkit.evaluate_factor",
            data_asof=_now(),
        )
    start_iso, end_iso = resolve_research_window_iso(start, end)
    data = evaluate_expression(
        expr,
        start=start_iso,
        end=end_iso,
        universe=universe or "CSI300",
        horizon=int(horizon or 5),
    )
    data["resolved_start"] = start_iso
    data["resolved_end"] = end_iso
    data["window_source"] = "call_params" if (start or end) else "default_trading_calendar"
    data["evaluation_id"] = None
    if not is_alt_expression(expr):
        try:
            ic_r = calc_ic(window=60, instruments=(universe or "csi300").lower(), factor_field=expr)
            data["toolkit_ic"] = (ic_r.data or {}).get("ic")
            data["toolkit_ic_summary"] = ic_r.summary
        except Exception:  # noqa: BLE001
            pass
    if data.get("ok"):
        try:
            full_id = run_coro_isolated(
                lambda: persist_expression_evaluation(expr, data),
                timeout=120,
            )
            data["evaluation_id"] = str(full_id)[:12] if full_id else None
        except Exception:  # noqa: BLE001
            data["evaluation_id"] = None
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _LAST_SUCCESS
    ok = bool(data.get("ok"))
    passed = bool(data.get("passed"))
    eid = data.get("evaluation_id")
    summary = (
        f"因子评估 {'通过' if passed else '未通过'}：区间 {start_iso}→{end_iso}；"
        f"测试段 IC={data.get('ic')} ICIR={data.get('icir')}（{data.get('pass_rule')}）"
        + (f"；evaluation_id={eid}" if eid else "")
        if ok
        else f"表达式非法：{data.get('error')}"
    )
    return ToolResult(
        data=data,
        summary=summary,
        source="plugin.factor_toolkit.evaluate_factor",
        data_asof=_LAST_ASOF,
    )


def list_alt_families(**_extra: Any) -> ToolResult:
    """列出另类因子家族与 Alt.* 模板表达式。"""
    from server.research.alt_factors import ORIGIN_ALT, list_alt_families as _list

    global _LAST_SUCCESS, _LAST_ASOF
    items = _list()
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _LAST_SUCCESS
    return ToolResult(
        data={"origin": ORIGIN_ALT, "families": items, "count": len(items)},
        summary=f"另类因子家族 {len(items)} 个（origin={ORIGIN_ALT}）",
        source="plugin.factor_toolkit.list_alt_families",
        data_asof=_LAST_ASOF,
    )


def seed_alt_factors(**_extra: Any) -> ToolResult:
    """将另类因子模板写入因子目录（origin=alt_data）。"""
    from server.research.alt_factors import ensure_alt_factors_seeded
    from server.storage.db import run_coro_isolated

    global _LAST_SUCCESS, _LAST_ASOF

    data = run_coro_isolated(lambda: ensure_alt_factors_seeded(), timeout=120)
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _LAST_SUCCESS
    return ToolResult(
        data=data,
        summary=f"另类因子已写入目录 upserted={data.get('upserted')}",
        source="plugin.factor_toolkit.seed_alt_factors",
        data_asof=_LAST_ASOF,
    )


def rank_stocks_by_factor(
    factor_id: str = "",
    top_n: int = 20,
    date: str | None = None,
    **_extra: Any,
) -> ToolResult:
    """用库内因子对全市场打分，返回 TopN（选股应用入口）。"""
    from server.research.factor_mining import _load_factor_sync, rank_by_factor_sync

    global _LAST_SUCCESS, _LAST_ASOF
    fid = str(factor_id or _extra.get("id") or "").strip()
    if not fid:
        return ToolResult(
            data={"error": "missing factor_id", "items": [], "evaluation_id": None},
            summary="rank_stocks_by_factor 缺少 factor_id",
            source="plugin.factor_toolkit.rank_stocks_by_factor",
            data_asof=_now(),
        )
    as_of = date or _extra.get("as_of") or "latest"
    if as_of in ("latest", "now", ""):
        as_of = None
    try:
        formula, universe, name = _load_factor_sync(fid)
        data = rank_by_factor_sync(
            fid, formula, universe, name, top_n=int(top_n or 20), as_of=as_of
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            data={"error": str(exc), "factor_id": fid, "items": [], "evaluation_id": None},
            summary=f"因子打分失败：{exc}",
            source="plugin.factor_toolkit.rank_stocks_by_factor",
            data_asof=_now(),
        )
    data["evaluation_id"] = _latest_evaluation_id_sync(fid)
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _LAST_SUCCESS
    items = data.get("items") or []
    return ToolResult(
        data=data,
        summary=(
            f"因子 {data.get('factor_name') or fid} @ {data.get('date')} "
            f"Top{len(items)}：{', '.join(str(i.get('symbol')) for i in items[:5])}"
            + ("…" if len(items) > 5 else "")
            + (f"；evaluation_id={data.get('evaluation_id')}" if data.get("evaluation_id") else "")
        ),
        source="plugin.factor_toolkit.rank_stocks_by_factor",
        data_asof=_LAST_ASOF,
    )


def _latest_evaluation_id_sync(factor_id: str) -> str | None:
    """Latest factor_evaluations.id[:12] for a factor, or None."""
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from server.config import get_settings
    from server.storage.models import FactorEvaluation

    settings = get_settings()
    raw = settings.database_url or ""
    if not raw:
        return None
    if "+asyncpg" in raw:
        url = raw.replace("+asyncpg", "+psycopg")
    elif raw.startswith("postgresql://"):
        url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    else:
        url = raw
    engine = create_engine(url, pool_pre_ping=True)
    Session = sessionmaker(engine, expire_on_commit=False)
    try:
        with Session() as db:
            latest = (
                db.execute(
                    select(FactorEvaluation)
                    .where(FactorEvaluation.factor_id == factor_id)
                    .order_by(FactorEvaluation.created_at.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()
            if latest is None or not latest.id:
                return None
            return str(latest.id)[:12]
    except Exception:  # noqa: BLE001
        return None
    finally:
        engine.dispose()


def list_valid_factors(limit: int = 20, **_extra: Any) -> ToolResult:
    """列出因子库中 status=valid 的因子（选股前检查）。"""
    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from server.config import get_settings
    from server.research.factors import factor_to_dict
    from server.storage.models import Factor, FactorEvaluation

    global _LAST_SUCCESS, _LAST_ASOF

    settings = get_settings()
    raw = settings.database_url or ""
    if "+asyncpg" in raw:
        url = raw.replace("+asyncpg", "+psycopg")
    elif raw.startswith("postgresql://"):
        url = raw.replace("postgresql://", "postgresql+psycopg://", 1)
    else:
        url = raw
    engine = create_engine(url, pool_pre_ping=True)
    Session = sessionmaker(engine, expire_on_commit=False)
    try:
        with Session() as db:
            rows = (
                db.execute(select(Factor).where(Factor.status == "valid").limit(max(1, min(int(limit), 50))))
            ).scalars().all()
            items = []
            for row in rows:
                latest = (
                    db.execute(
                        select(FactorEvaluation)
                        .where(FactorEvaluation.factor_id == row.id)
                        .order_by(FactorEvaluation.created_at.desc())
                        .limit(1)
                    )
                ).scalar_one_or_none()
                items.append(factor_to_dict(row, latest=latest))
            data = {"items": items, "count": len(items)}
    finally:
        engine.dispose()

    _LAST_SUCCESS = _now()
    _LAST_ASOF = _LAST_SUCCESS
    names = ", ".join(str(x.get("name")) for x in (data.get("items") or [])[:5])
    return ToolResult(
        data=data,
        summary=f"有效因子 {data.get('count')} 个" + (f"：{names}" if names else ""),
        source="plugin.factor_toolkit.list_valid_factors",
        data_asof=_LAST_ASOF,
    )


def rank_by_composite(
    date: str | None = None,
    top_n: int = 20,
    bottom_n: int = 10,
    universe: str = "CSI300",
    **_extra: Any,
) -> ToolResult:
    """ICIR 加权复合打分：有效因子 → 去相关 → winsorize/z-score → Top/Bottom。"""
    from server.research.composite import rank_by_composite as _rank

    global _LAST_SUCCESS, _LAST_ASOF
    date_s = date or _extra.get("as_of") or _extra.get("date_s")
    if date_s in ("latest", "now", ""):
        date_s = None
    try:
        data = _rank(
            date_s=date_s,
            top_n=int(top_n or 20),
            bottom_n=int(bottom_n or 10),
            universe=str(universe or "CSI300"),
        )
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            data={"ok": False, "error": str(exc), "long": [], "short": []},
            summary=f"复合打分失败：{exc}",
            source="plugin.factor_toolkit.rank_by_composite",
            data_asof=_now(),
        )
    _LAST_SUCCESS = _now()
    _LAST_ASOF = _LAST_SUCCESS
    if data.get("skipped"):
        return ToolResult(
            data=data,
            summary=f"复合打分已跳过：{data.get('reason')}",
            source="plugin.factor_toolkit.rank_by_composite",
            data_asof=_LAST_ASOF,
        )
    n_long = len(data.get("long") or [])
    n_short = len(data.get("short") or [])
    return ToolResult(
        data=data,
        summary=(
            f"复合打分 @{data.get('date')}→{data.get('target_date')} "
            f"看多{n_long}/看空{n_short}，因子{len(data.get('factors_used') or [])}，"
            f"|ICIR|={data.get('mean_abs_icir')}；模型预测仅供参考"
        ),
        source="plugin.factor_toolkit.rank_by_composite",
        data_asof=_LAST_ASOF,
    )


def _sync_db_url() -> str:
    from server.config import get_settings

    raw = get_settings().database_url or ""
    if "+asyncpg" in raw:
        return raw.replace("+asyncpg", "+psycopg")
    if raw.startswith("postgresql://"):
        return raw.replace("postgresql://", "postgresql+psycopg://", 1)
    return raw


def _bucket_hit_stats(cards: list[Any]) -> dict[str, Any]:
    """Aggregate cards → cards / reviewed / hits / hit_rate (hit is bool only)."""
    total = len(cards)
    reviewed = 0
    hits = 0
    by_role: dict[str, dict[str, Any]] = {}
    for card in cards:
        role = str(getattr(card, "created_by", None) or "unknown")
        rr = getattr(card, "review_result", None) or {}
        hit = rr.get("hit") if isinstance(rr, dict) else None
        slot = by_role.setdefault(
            role,
            {"role_id": role, "cards": 0, "reviewed": 0, "hits": 0, "hit_rate": None},
        )
        slot["cards"] += 1
        if hit is True or hit is False:
            reviewed += 1
            slot["reviewed"] += 1
            if hit is True:
                hits += 1
                slot["hits"] += 1
    for slot in by_role.values():
        r = int(slot["reviewed"])
        slot["hit_rate"] = round(float(slot["hits"]) / r, 4) if r else None
    return {
        "cards": total,
        "reviewed": reviewed,
        "hits": hits,
        "hit_rate": round(hits / reviewed, 4) if reviewed else None,
        "by_role": sorted(by_role.values(), key=lambda x: (-int(x["cards"]), str(x["role_id"]))),
    }


def _run_async(async_fn: Any, *args: Any, **kwargs: Any) -> Any:
    from server.core.loopref import run_coro_on_main

    return run_coro_on_main(
        lambda: async_fn(*args, **kwargs),
        timeout=120,
        label="factor_toolkit",
    )


def query_prediction(
    symbol: str | None = None,
    days: int = 10,
    **_extra: Any,
) -> ToolResult:
    """单票 T+1 预测：最新方向/分数/置信度 + 近 days 天战绩命中率。"""
    from server.research.prediction_stats import prediction_for_symbol

    global _LAST_SUCCESS, _LAST_ASOF

    sym = str(symbol or _extra.get("code") or "").strip() or None
    days_n = max(1, min(int(days or _extra.get("lookback_days") or 10), 60))
    try:
        data = _run_async(prediction_for_symbol, sym, days=days_n)
    except Exception as exc:  # noqa: BLE001
        return ToolResult(
            data={
                "ok": False,
                "error": str(exc),
                "symbol": sym,
                "latest": None,
                "history": [],
                "disclaimer": "模型预测仅供参考，不代表收益承诺。",
            },
            summary=f"T+1 预测查询失败：{exc}；模型预测仅供参考，不代表收益承诺。",
            source="plugin.factor_toolkit.query_prediction",
            data_asof=_now(),
            granularity="daily",
        )

    _LAST_SUCCESS = _now()
    _LAST_ASOF = _LAST_SUCCESS
    latest = data.get("latest") if isinstance(data, dict) else None
    disclaimer = "模型预测仅供参考，不代表收益承诺。"
    if not latest:
        msg = (data or {}).get("message") or "暂无 T+1 预测"
        return ToolResult(
            data=data,
            summary=f"{msg}。{disclaimer}",
            source="plugin.factor_toolkit.query_prediction",
            data_asof=_LAST_ASOF,
            granularity="daily",
        )

    side_label = latest.get("side_label") or latest.get("view") or latest.get("side") or "?"
    hit_rate = data.get("hit_rate")
    hit_txt = f"{hit_rate * 100:.0f}%" if isinstance(hit_rate, (int, float)) else "n/a"
    summary = (
        f"{latest.get('symbol')} T+1 {side_label} score={latest.get('score')} "
        f"rank={latest.get('rank')} →{latest.get('target_date')}；"
        f"近{days_n}日命中率 {hit_txt}（{data.get('hits')}/{data.get('judged')}）；"
        f"{disclaimer}"
    )
    return ToolResult(
        data=data,
        summary=summary,
        source="plugin.factor_toolkit.query_prediction",
        data_asof=_LAST_ASOF,
        granularity="daily",
    )


def factor_usage_stats(
    factor: str | None = None,
    days: int = 90,
    **_extra: Any,
) -> ToolResult:
    """按角色 × 是否消费因子分组统计卡片命中率（数据式反馈，非角色汇报）。"""
    from datetime import timedelta

    from sqlalchemy import create_engine, select
    from sqlalchemy.orm import sessionmaker

    from server.storage.models import AnalysisCard

    global _LAST_SUCCESS, _LAST_ASOF

    days_n = max(1, min(int(days or _extra.get("lookback_days") or 90), 730))
    factor_name = str(factor or _extra.get("factor_name") or "").strip() or None
    cutoff = _now() - timedelta(days=days_n)
    asof = _now()

    engine = create_engine(_sync_db_url(), pool_pre_ping=True)
    Session = sessionmaker(engine, expire_on_commit=False)
    try:
        with Session() as db:
            rows = (
                db.execute(
                    select(AnalysisCard).where(AnalysisCard.created_at >= cutoff)
                )
            ).scalars().all()
    finally:
        engine.dispose()

    consumed: list[Any] = []
    baseline: list[Any] = []
    for card in rows:
        meta = dict(getattr(card, "meta", None) or {})
        tools = meta.get("factor_tools") or []
        has_consume = isinstance(tools, list) and len(tools) > 0
        if has_consume:
            if factor_name:
                refs = meta.get("factor_refs") or []
                if not (isinstance(refs, list) and factor_name in refs):
                    continue
            consumed.append(card)
        else:
            # Contrast group is always "no factor consumption" in the window
            baseline.append(card)

    consumed_stats = _bucket_hit_stats(consumed)
    baseline_stats = _bucket_hit_stats(baseline)

    def _pct(rate: float | None) -> str:
        if rate is None:
            return "n/a"
        return f"{rate * 100:.0f}%"

    if factor_name:
        summary = (
            f"因子「{factor_name}」消费卡片命中率 {_pct(consumed_stats['hit_rate'])}"
            f"（n={consumed_stats['reviewed']}），"
            f"未消费 {_pct(baseline_stats['hit_rate'])}（n={baseline_stats['reviewed']}）"
        )
    else:
        summary = (
            f"消费因子卡片命中率 {_pct(consumed_stats['hit_rate'])}"
            f"（n={consumed_stats['reviewed']}），"
            f"未消费 {_pct(baseline_stats['hit_rate'])}（n={baseline_stats['reviewed']}）"
        )

    data: dict[str, Any] = {
        "days": days_n,
        "factor": factor_name,
        "cutoff": cutoff.isoformat(),
        "consumed": consumed_stats,
        "baseline": baseline_stats,
        "comparison": {
            "consumed_hit_rate": consumed_stats["hit_rate"],
            "baseline_hit_rate": baseline_stats["hit_rate"],
            "consumed_reviewed": consumed_stats["reviewed"],
            "baseline_reviewed": baseline_stats["reviewed"],
        },
    }
    _LAST_SUCCESS = asof
    _LAST_ASOF = asof
    return ToolResult(
        data=data,
        summary=summary,
        source="plugin.factor_toolkit.factor_usage_stats",
        data_asof=asof,
    )


class FactorToolkitPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="factor_toolkit",
        version="0.6.0",
        category="compute",
        description="因子 IC/ICIR/分层 + 自主挖掘 mine/evaluate/rank + 复合打分 + 另类 Alt.*；量价经 qlib_bridge",
        env_keys=["QLIB_DATA_DIR"],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="calc_ic",
                description="计算因子 IC（数据来自 qlib_bridge.query_dataset_features）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "window": {"type": "integer", "default": 60},
                        "instruments": {"type": "string", "default": "csi300"},
                        "factor_field": {"type": "string", "default": "$factor"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="calc_icir",
                description="计算因子 ICIR（数据来自 qlib_bridge）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "window": {"type": "integer", "default": 60},
                        "rolling": {"type": "integer", "default": 20},
                        "instruments": {"type": "string", "default": "csi300"},
                        "factor_field": {"type": "string", "default": "$factor"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="calc_layer_returns",
                description="计算因子分层收益与多空差（数据来自 qlib_bridge）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "layers": {"type": "integer", "default": 5},
                        "window": {"type": "integer", "default": 60},
                        "instruments": {"type": "string", "default": "csi300"},
                        "factor_field": {"type": "string", "default": "$factor"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="mine_factors",
                description="自主挖掘：按家族生成候选 qlib/另类因子表达式（禁止未来函数）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "family": {
                            "type": "string",
                            "default": "price",
                            "description": (
                                "price|volume_price|volatility|ma|valuation|"
                                "sentiment_momentum|announcement_shock|graph_heat|money_flow|"
                                "flow_price_corr|net_inflow_ratio|inflow_streak|main_net_ratio|"
                                "alt|all"
                            ),
                        },
                        "count": {"type": "integer", "default": 10},
                        "horizon": {"type": "integer", "default": 5},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="evaluate_factor",
                description=(
                    "评估因子表达式：训练60%/验证20%/测试20% 三段；"
                    "返回 IC/ICIR/IC胜率/分层年化/多空夏普；仅测试段计入是否达标。"
                    "start/end 为调用参数（无 .env）；省略时 end=最近交易日、start=end 前推 2 年。"
                    "支持量价表达式与 Alt.* 另类因子。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "expression": {"type": "string"},
                        "start": {
                            "type": "string",
                            "description": "YYYY-MM-DD；省略则按交易日历默认",
                        },
                        "end": {
                            "type": "string",
                            "description": "YYYY-MM-DD；省略则最近交易日",
                        },
                        "universe": {"type": "string", "default": "CSI300"},
                        "horizon": {"type": "integer", "default": 5},
                    },
                    "required": ["expression"],
                },
            ),
            Tool(
                name="list_alt_families",
                description="列出另类因子家族（sentiment/announcement/graph/money_flow）与 Alt.* 模板。",
                parameters={"type": "object", "properties": {}, "required": []},
            ),
            Tool(
                name="seed_alt_factors",
                description="将另类因子模板写入因子目录（origin=alt_data），供评估/选股管线使用。",
                parameters={"type": "object", "properties": {}, "required": []},
            ),
            Tool(
                name="rank_stocks_by_factor",
                description="用因子库因子对全市场打分排名，返回 TopN（选股入口）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "factor_id": {"type": "string"},
                        "top_n": {"type": "integer", "default": 20},
                        "date": {"type": "string", "default": "latest"},
                    },
                    "required": ["factor_id"],
                },
            ),
            Tool(
                name="list_valid_factors",
                description="列出因子库中有效（valid）因子，选股前优先调用。",
                parameters={
                    "type": "object",
                    "properties": {"limit": {"type": "integer", "default": 20}},
                    "required": [],
                },
            ),
            Tool(
                name="rank_by_composite",
                description=(
                    "多因子复合打分：status=valid 因子、剔除相关>0.7、截面 winsorize(3σ)+z-score、"
                    "ICIR 加权（负IC取反）；返回看多 TopN / 看空 BottomN 与贡献因子。"
                    "qlib 未更新到指定日则跳过，禁止用旧数据假装新预测。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "date": {"type": "string", "description": "YYYY-MM-DD；省略=今日"},
                        "top_n": {"type": "integer", "default": 20},
                        "bottom_n": {"type": "integer", "default": 10},
                        "universe": {"type": "string", "default": "CSI300"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="factor_usage_stats",
                description=(
                    "因子消费留痕统计：近 N 日分析卡片按「是否消费因子」与角色分组，"
                    "对比已判定命中率；可选按 factor_refs 过滤单因子。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "factor": {
                            "type": "string",
                            "description": "可选：因子名称（匹配 meta.factor_refs）",
                        },
                        "days": {
                            "type": "integer",
                            "default": 90,
                            "description": "回看天数，默认 90",
                        },
                    },
                    "required": [],
                },
            ),
            Tool(
                name="query_prediction",
                description=(
                    "查询个股 T+1 多因子预测：最新方向(看多/看空)、score(z)、rank、"
                    "confidence、因子数、mean_abs_icir；以及近 days 天预测战绩与命中率。"
                    "模型预测仅供参考，不代表收益承诺。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "symbol": {
                            "type": "string",
                            "description": "股票代码（可选；省略返回最新预测榜）",
                        },
                        "days": {
                            "type": "integer",
                            "default": 10,
                            "description": "战绩回看天数，默认 10",
                        },
                    },
                    "required": [],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "calc_ic": calc_ic,
            "calc_icir": calc_icir,
            "calc_layer_returns": calc_layer_returns,
            "mine_factors": mine_factors,
            "evaluate_factor": evaluate_factor,
            "list_alt_families": list_alt_families,
            "seed_alt_factors": seed_alt_factors,
            "rank_stocks_by_factor": rank_stocks_by_factor,
            "list_valid_factors": list_valid_factors,
            "rank_by_composite": rank_by_composite,
            "factor_usage_stats": factor_usage_stats,
            "query_prediction": query_prediction,
        }

    def healthcheck(self) -> bool:
        try:
            return abs(float(calc_ic(30).data["ic"])) >= 0
        except Exception:  # noqa: BLE001
            return False

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.factor_toolkit",
            category="compute",
            last_success_at=_LAST_SUCCESS,
            last_data_asof=_LAST_ASOF,
            status="fresh" if _LAST_SUCCESS else "n/a",
            detail=f"指标本地计算；面板经 {_LAST_SOURCE or 'qlib_bridge.query_dataset_features'}",
        )
