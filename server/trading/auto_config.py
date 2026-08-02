"""Auto-trading config in app_settings (hot-read; no env)."""

from __future__ import annotations

from datetime import date, datetime, timezone
from typing import Any
from uuid import uuid4

from server.research import app_settings as settings_svc

KEY_TRADING_AUTO = "trading.auto"
GROUP_TRADING = "trading"
LABEL_TRADING_AUTO = "模拟盘自动交易"

DEFAULT_AUTO: dict[str, Any] = {
    "enabled": False,
    "target_return_pct": 10.0,
    "deadline": None,  # YYYY-MM-DD
    "max_positions": 4,
    "max_position_pct": 40.0,
    "stop_loss_pct": -8.0,
    "take_profit_pct": 15.0,
    "max_daily_orders": 0,  # 0 = unlimited
    "min_interval_minutes": 30,  # 0 = run on every trigger
    "consult_enabled": True,
    "consult_top_n": 10,
    "universe": "全A非ST",
    "mechanical_top_k": 4,
    "qty_pct_min": 5.0,
    # experiment round bookkeeping
    "round_id": None,
    "round_started_at": None,
    "round_start_equity": None,
    "history_rounds": [],
}


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


async def get_auto_config() -> dict[str, Any]:
    row = await settings_svc.get_setting(KEY_TRADING_AUTO)
    cfg = dict(DEFAULT_AUTO)
    if row and isinstance(row.get("value"), dict):
        cfg.update(row["value"])
    cfg["enabled"] = bool(cfg.get("enabled"))
    return cfg


async def save_auto_config(value: dict[str, Any], *, confirm_enable: bool = False) -> dict[str, Any]:
    """Upsert trading.auto. Enabling requires confirm_enable=True (UI second confirm)."""
    current = await get_auto_config()
    merged = dict(current)
    for k, v in (value or {}).items():
        if k in {"history_rounds"}:
            continue
        merged[k] = v

    new_enabled = bool(merged.get("enabled"))
    was_enabled = bool(current.get("enabled"))

    if new_enabled and not was_enabled and not confirm_enable:
        raise ValueError("首次开启自动交易需二次确认（confirm_enable=true）")

    # Start a new experiment round when turning on
    if new_enabled and not was_enabled:
        from server.trading import engine as te

        summary = await te.account_summary()
        merged["round_id"] = uuid4().hex
        merged["round_started_at"] = _now_iso()
        merged["round_start_equity"] = float(summary.get("total_assets") or summary.get("initial_cash") or 10000)
        if not merged.get("deadline"):
            # default: 90 calendar days
            from datetime import timedelta

            merged["deadline"] = (date.today() + timedelta(days=90)).isoformat()

    # Close round when turning off
    if was_enabled and not new_enabled and current.get("round_id"):
        closed = _close_round(current, reason="manual_disable")
        hist = list(current.get("history_rounds") or [])
        hist.append(closed)
        merged["history_rounds"] = hist[-50:]
        merged["round_id"] = None
        merged["round_started_at"] = None
        merged["round_start_equity"] = None

    merged["enabled"] = new_enabled
    saved = await settings_svc.upsert_setting(
        KEY_TRADING_AUTO,
        merged,
        group=GROUP_TRADING,
        label=LABEL_TRADING_AUTO,
    )
    return saved


def _close_round(cfg: dict[str, Any], *, reason: str, end_equity: float | None = None) -> dict[str, Any]:
    start_eq = float(cfg.get("round_start_equity") or 0)
    end_eq = float(end_equity) if end_equity is not None else start_eq
    target = float(cfg.get("target_return_pct") or 10) / 100.0
    ret = ((end_eq - start_eq) / start_eq) if start_eq else 0.0
    return {
        "round_id": cfg.get("round_id"),
        "started_at": cfg.get("round_started_at"),
        "ended_at": _now_iso(),
        "deadline": cfg.get("deadline"),
        "target_return_pct": cfg.get("target_return_pct"),
        "start_equity": start_eq,
        "end_equity": end_eq,
        "realized_return": round(ret, 6),
        "hit_target": ret >= target - 1e-9,
        "reason": reason,
    }


async def maybe_close_round_on_progress(cfg: dict[str, Any], *, equity: float) -> dict[str, Any]:
    """If target hit or deadline passed while enabled, archive round (keep enabled until user toggles)."""
    if not cfg.get("enabled") or not cfg.get("round_id"):
        return cfg
    start_eq = float(cfg.get("round_start_equity") or 0)
    target = float(cfg.get("target_return_pct") or 10) / 100.0
    ret = ((equity - start_eq) / start_eq) if start_eq else 0.0
    deadline = cfg.get("deadline")
    past_deadline = False
    if deadline:
        try:
            past_deadline = date.today() >= date.fromisoformat(str(deadline)[:10])
        except ValueError:
            past_deadline = False
    if ret >= target - 1e-9 or past_deadline:
        reason = "target_hit" if ret >= target - 1e-9 else "deadline"
        closed = _close_round(cfg, reason=reason, end_equity=equity)
        hist = list(cfg.get("history_rounds") or [])
        hist.append(closed)
        # start next round automatically if still enabled and deadline not the only reason
        new_cfg = dict(cfg)
        new_cfg["history_rounds"] = hist[-50:]
        if reason == "target_hit":
            new_cfg["round_id"] = uuid4().hex
            new_cfg["round_started_at"] = _now_iso()
            new_cfg["round_start_equity"] = equity
        else:
            new_cfg["enabled"] = False
            new_cfg["round_id"] = None
            new_cfg["round_started_at"] = None
            new_cfg["round_start_equity"] = None
        await settings_svc.upsert_setting(
            KEY_TRADING_AUTO,
            new_cfg,
            group=GROUP_TRADING,
            label=LABEL_TRADING_AUTO,
        )
        return new_cfg
    return cfg


def progress_snapshot(cfg: dict[str, Any], *, equity: float, as_of: date | None = None) -> dict[str, Any]:
    """Return / target / time progress for UI."""
    today = as_of or date.today()
    start_eq = float(cfg.get("round_start_equity") or equity or 0)
    target_pct = float(cfg.get("target_return_pct") or 10)
    cur_ret = ((equity - start_eq) / start_eq) if start_eq else 0.0
    cur_pct = cur_ret * 100.0
    ret_progress = min(1.0, max(0.0, cur_pct / target_pct)) if target_pct else 0.0

    started = cfg.get("round_started_at")
    start_d = today
    if started:
        try:
            start_d = datetime.fromisoformat(str(started).replace("Z", "+00:00")).date()
        except ValueError:
            start_d = today
    deadline_s = cfg.get("deadline")
    end_d = start_d
    if deadline_s:
        try:
            end_d = date.fromisoformat(str(deadline_s)[:10])
        except ValueError:
            end_d = start_d
    total_days = max(1, (end_d - start_d).days)
    elapsed = max(0, (today - start_d).days)
    remain = max(0, (end_d - today).days)
    time_progress = min(1.0, elapsed / total_days)
    # daily return needed to hit target
    remain_ret = max(0.0, (target_pct / 100.0) - cur_ret)
    daily_need = None
    if remain > 0 and remain_ret > 0:
        # approx compound-free daily
        daily_need = remain_ret / remain

    return {
        "current_return_pct": round(cur_pct, 4),
        "target_return_pct": target_pct,
        "return_progress": round(ret_progress, 4),
        "time_progress": round(time_progress, 4),
        "days_elapsed": elapsed,
        "days_remaining": remain,
        "days_total": total_days,
        "daily_return_needed_pct": round(daily_need * 100, 4) if daily_need is not None else None,
        "deadline": deadline_s,
        "round_id": cfg.get("round_id"),
        "enabled": bool(cfg.get("enabled")),
        "start_equity": start_eq,
        "equity": equity,
    }
