"""Paper trading REST API."""

from __future__ import annotations

from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from server.trading import engine as te

router = APIRouter(prefix="/api/paper", tags=["paper"])


class OrderBody(BaseModel):
    symbol: str = Field(min_length=1)
    side: Literal["buy", "sell"]
    quantity: float = Field(gt=0)
    price: float | None = Field(default=None, gt=0)
    card_id: str | None = None
    note: str | None = Field(default=None, max_length=200)
    account_id: str | None = None


@router.post("/orders")
async def api_place_order(body: OrderBody) -> dict[str, Any]:
    try:
        note = body.note
        if note is not None:
            note = note.strip()[:200] or None
        return await te.place_order(
            account_id=body.account_id,
            symbol=body.symbol,
            side=body.side,
            quantity=body.quantity,
            price=body.price,
            card_id=body.card_id,
            note=note,
        )
    except te.OrderError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc


@router.get("/account")
async def api_account(account_id: str | None = None) -> dict[str, Any]:
    try:
        return await te.account_summary(account_id)
    except te.OrderError as exc:
        raise HTTPException(status_code=404, detail=exc.to_dict()) from exc


@router.get("/accounts")
async def api_accounts() -> dict[str, Any]:
    """List builtin paper accounts (user / agent / mechanical)."""
    items = await te.list_accounts()
    return {"items": items, "count": len(items)}


@router.get("/decisions")
async def api_decisions(
    account_id: str | None = None,
    days: int = Query(60, ge=1, le=365),
) -> dict[str, Any]:
    """Unified decision log by account (user notes / AutoTradeLog / mechanical rebalance)."""
    items = await te.list_decisions(account_id=account_id, days=days)
    return {"items": items, "count": len(items)}


@router.get("/orders")
async def api_list_orders(
    symbol: str | None = None,
    days: int = Query(90, ge=1, le=730),
    limit: int = Query(200, ge=1, le=500),
    account_id: str | None = None,
) -> dict[str, Any]:
    items = await te.list_orders(account_id=account_id, symbol=symbol, days=days, limit=limit)
    return {"items": items, "count": len(items)}


@router.get("/positions")
async def api_positions(account_id: str | None = None) -> dict[str, Any]:
    items = await te.list_positions_paper(account_id)
    return {"items": items, "count": len(items)}


@router.get("/equity")
async def api_equity(
    days: int = Query(120, ge=7, le=730),
    account_id: str | None = None,
) -> dict[str, Any]:
    items = await te.equity_curve(account_id=account_id, days=days)
    return {"items": items, "count": len(items)}


@router.get("/equity/compare")
async def api_equity_compare(days: int = Query(120, ge=7, le=730)) -> dict[str, Any]:
    """Agent vs 机械基准 dual curves + alpha."""
    return await te.equity_compare(days=days)


@router.get("/symbols")
async def api_symbol_search(q: str = Query("", max_length=32)) -> dict[str, Any]:
    items = await te.search_symbols(q)
    return {"items": items, "count": len(items)}


@router.post("/settle")
async def api_settle(account_id: str | None = None, all_accounts: bool = False) -> dict[str, Any]:
    """Manual settle (same as 15:45 job)."""
    if all_accounts or account_id is None:
        return await te.settle_all_paper()
    return await te.settle_daily(account_id=account_id)


class AutoConfigBody(BaseModel):
    enabled: bool | None = None
    target_return_pct: float | None = None
    deadline: str | None = None
    max_positions: int | None = Field(default=None, ge=1, le=20)
    max_position_pct: float | None = Field(default=None, ge=1, le=100)
    stop_loss_pct: float | None = None
    take_profit_pct: float | None = None
    max_daily_orders: int | None = Field(default=None, ge=1, le=50)
    universe: str | None = None
    mechanical_top_k: int | None = Field(default=None, ge=1, le=20)
    qty_pct_min: float | None = Field(default=None, ge=1, le=100)
    consult_enabled: bool | None = None
    consult_top_n: int | None = Field(default=None, ge=3, le=10)
    confirm_enable: bool = False


@router.get("/auto/config")
async def api_get_auto_config() -> dict[str, Any]:
    from server.trading import auto_config as acfg

    cfg = await acfg.get_auto_config()
    summary = await te.account_summary()
    progress = acfg.progress_snapshot(cfg, equity=float(summary.get("total_assets") or 0))
    return {"key": acfg.KEY_TRADING_AUTO, "value": cfg, "progress": progress}


@router.put("/auto/config")
async def api_put_auto_config(body: AutoConfigBody) -> dict[str, Any]:
    from server.trading import auto_config as acfg

    payload = {k: v for k, v in body.model_dump().items() if k != "confirm_enable" and v is not None}
    try:
        saved = await acfg.save_auto_config(payload, confirm_enable=body.confirm_enable)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    summary = await te.account_summary()
    progress = acfg.progress_snapshot(
        saved.get("value") or {},
        equity=float(summary.get("total_assets") or 0),
    )
    return {**saved, "progress": progress}


@router.get("/auto/logs")
async def api_auto_logs(days: int = Query(60, ge=1, le=365)) -> dict[str, Any]:
    from server.trading import auto_trade as at

    items = await at.list_auto_logs(days=days)
    return {"items": items, "count": len(items)}


@router.get("/auto/experiments")
async def api_auto_experiments() -> dict[str, Any]:
    from server.trading import auto_trade as at

    return await at.experiment_stats()


@router.post("/auto/run")
async def api_auto_run(force: bool = False) -> dict[str, Any]:
    """Manual trigger (respects enabled unless force=true)."""
    from server.trading import auto_trade as at

    return await at.run_auto_trade(force=force)


class ResetAllBody(BaseModel):
    initial_cash: float | None = Field(default=None, gt=0)
    reason: str = Field(min_length=1, max_length=500)
    confirm: str = Field(min_length=1)


class ResetAccountBody(BaseModel):
    initial_cash: float | None = Field(default=None, gt=0)
    reason: str = Field(min_length=1, max_length=500)
    confirm: str = Field(min_length=1)


@router.post("/accounts/reset_all")
async def api_reset_all_paper(body: ResetAllBody) -> dict[str, Any]:
    from server.trading import paper_reset as pr

    if body.confirm.strip() != "RESET_ALL":
        raise HTTPException(status_code=400, detail="confirm 必须为 RESET_ALL")
    try:
        return await pr.reset_all_paper(initial_cash=body.initial_cash, reason=body.reason.strip())
    except pr.PaperResetError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc


@router.post("/accounts/{account_id}/reset")
async def api_reset_paper_account(account_id: str, body: ResetAccountBody) -> dict[str, Any]:
    from server.trading import paper_reset as pr

    if body.confirm.strip() != account_id:
        raise HTTPException(status_code=400, detail=f"confirm 必须为账户 id：{account_id}")
    try:
        return await pr.reset_paper_account(
            account_id,
            initial_cash=body.initial_cash,
            reason=body.reason.strip(),
        )
    except pr.PaperResetError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc


@router.get("/accounts/{account_id}/archives")
async def api_list_paper_archives(account_id: str) -> dict[str, Any]:
    from server.trading import paper_reset as pr

    try:
        items = await pr.list_paper_archives(account_id)
    except pr.PaperResetError as exc:
        raise HTTPException(status_code=400, detail=exc.to_dict()) from exc
    return {"items": items, "count": len(items)}


@router.get("/accounts/{account_id}/archives/{archive_id}")
async def api_get_paper_archive(account_id: str, archive_id: str) -> dict[str, Any]:
    from server.trading import paper_reset as pr

    try:
        return await pr.get_paper_archive(account_id, archive_id)
    except pr.PaperResetError as exc:
        raise HTTPException(status_code=404, detail=exc.to_dict()) from exc
