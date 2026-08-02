"""Classification tools: boards + tags for agents."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from server.core.tools import ToolResult
from server.plugins.base import AlphaFlowPlugin, FreshnessReport, PluginSpec, Tool, ToolHandler

_LAST_SUCCESS: datetime | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _run_async(async_fn, *args: Any, **kwargs: Any) -> Any:
    """Bridge board/tag DB coroutines to the FastAPI main loop (shared asyncpg)."""
    from server.core.loopref import run_coro_on_main

    return run_coro_on_main(
        lambda: async_fn(*args, **kwargs),
        timeout=180,
        label="classification",
    )


def query_boards(type: str | None = None, keyword: str | None = None, **_extra: Any) -> ToolResult:
    from server.market import boards as board_svc

    global _LAST_SUCCESS
    data = _run_async(board_svc.list_boards, board_type=type or None, keyword=keyword)
    _LAST_SUCCESS = _now()
    n = data.get("count") or 0
    return ToolResult(
        data=data,
        summary=f"板块清单 {n} 个" + (f"（类型={type}）" if type else ""),
        source="plugin.classification.query_boards",
        data_asof=_LAST_SUCCESS,
    )


def query_board_members(board: str = "", limit: int = 200, **_extra: Any) -> ToolResult:
    from server.market import boards as board_svc

    global _LAST_SUCCESS
    if not board:
        return ToolResult(
            data={"ok": False, "error": "missing board"},
            summary="query_board_members 缺少 board",
            source="plugin.classification.query_board_members",
            data_asof=_now(),
        )
    data = _run_async(board_svc.list_board_members, board, limit=limit)
    _LAST_SUCCESS = _now()
    symbols = list(data.get("symbols") or [])[: min(int(limit), 50)]
    data["screen_hint"] = {
        "tool": "screen_stocks",
        "note": "可对成分股再筛条件；或对 symbols 调用 batch_query_quote",
        "sample_symbols": symbols[:10],
    }
    return ToolResult(
        data=data,
        summary=(
            f"板块 {board} 成分 {(data.get('count') or 0)} 只"
            if data.get("ok")
            else str(data.get("error") or "失败")
        ),
        source="plugin.classification.query_board_members",
        data_asof=_LAST_SUCCESS,
    )


def assign_tag(
    symbols: Any = None,
    tag: str = "",
    reason: str | None = None,
    created_by: str = "agent",
    **_extra: Any,
) -> ToolResult:
    from server.market import tags as tag_svc

    global _LAST_SUCCESS
    if isinstance(symbols, str):
        syms = [s.strip() for s in symbols.replace(";", ",").split(",") if s.strip()]
    else:
        syms = list(symbols or [])
    if not tag or not syms:
        return ToolResult(
            data={"ok": False, "error": "需要 symbols 与 tag"},
            summary="assign_tag 参数不足",
            source="plugin.classification.assign_tag",
            data_asof=_now(),
        )
    data = _run_async(
        tag_svc.assign_tag,
        syms,
        tag,
        reason=reason,
        created_by=created_by or "agent",
    )
    _LAST_SUCCESS = _now()
    ok = bool(data.get("ok"))
    return ToolResult(
        data=data,
        summary=(
            f"已为 {len(data.get('assigned') or [])} 只股票打标签「{tag}」"
            if ok
            else str(data.get("error") or "打标失败")
        ),
        source="plugin.classification.assign_tag",
        data_asof=_LAST_SUCCESS,
    )


def remove_tag(symbols: Any = None, tag: str = "", **_extra: Any) -> ToolResult:
    from server.market import tags as tag_svc

    global _LAST_SUCCESS
    if isinstance(symbols, str):
        syms = [s.strip() for s in symbols.replace(";", ",").split(",") if s.strip()]
    else:
        syms = list(symbols or [])
    data = _run_async(tag_svc.remove_tag, syms, tag)
    _LAST_SUCCESS = _now()
    return ToolResult(
        data=data,
        summary=f"已移除标签「{tag}」×{len(data.get('removed') or [])}" if data.get("ok") else str(data.get("error")),
        source="plugin.classification.remove_tag",
        data_asof=_LAST_SUCCESS,
    )


def query_tags(**_extra: Any) -> ToolResult:
    from server.market import tags as tag_svc

    global _LAST_SUCCESS
    data = _run_async(tag_svc.list_tags)
    _LAST_SUCCESS = _now()
    return ToolResult(
        data=data,
        summary=f"标签 {data.get('count')} 个",
        source="plugin.classification.query_tags",
        data_asof=_LAST_SUCCESS,
    )


def query_by_tag(tag: str = "", **_extra: Any) -> ToolResult:
    from server.market import tags as tag_svc

    global _LAST_SUCCESS
    if not tag:
        return ToolResult(
            data={"ok": False, "error": "missing tag"},
            summary="query_by_tag 缺少 tag",
            source="plugin.classification.query_by_tag",
            data_asof=_now(),
        )
    data = _run_async(tag_svc.query_by_tag, tag)
    _LAST_SUCCESS = _now()
    return ToolResult(
        data=data,
        summary=(
            f"标签「{tag}」成员 {data.get('count')} 只"
            if data.get("ok")
            else str(data.get("error") or "失败")
        ),
        source="plugin.classification.query_by_tag",
        data_asof=_LAST_SUCCESS,
    )


def _norm_symbols(symbols: Any) -> list[str]:
    if symbols is None:
        return []
    if isinstance(symbols, str):
        raw = [symbols]
    elif isinstance(symbols, list):
        raw = symbols
    else:
        raw = [symbols]
    out: list[str] = []
    for s in raw:
        code = "".join(ch for ch in str(s or "") if ch.isdigit())[-6:]
        if len(code) == 6 and code not in out:
            out.append(code)
    return out


def add_watchlist(
    symbols: Any = None,
    symbol: str | None = None,
    name: str | None = None,
    notes: str | None = None,
    **_extra: Any,
) -> ToolResult:
    """仅在用户明确要求「加入自选」时调用；禁止分析过程自动加自选。"""
    from server.memory import working

    global _LAST_SUCCESS
    codes = _norm_symbols(symbols if symbols is not None else symbol)
    if not codes:
        return ToolResult(
            data={"ok": False, "error": "missing symbols", "added": []},
            summary="add_watchlist 缺少股票代码",
            source="plugin.classification.add_watchlist",
            data_asof=_now(),
        )
    added: list[dict[str, Any]] = []
    for code in codes:
        row = _run_async(
            working.upsert_watchlist,
            code,
            name=name if len(codes) == 1 else None,
            notes=notes,
        )
        added.append(row)
    _LAST_SUCCESS = _now()
    return ToolResult(
        data={"ok": True, "added": added, "count": len(added)},
        summary=f"已加入自选 {len(added)} 只：{', '.join(codes)}",
        source="plugin.classification.add_watchlist",
        data_asof=_LAST_SUCCESS,
    )


def remove_watchlist(
    symbols: Any = None,
    symbol: str | None = None,
    **_extra: Any,
) -> ToolResult:
    """仅在用户明确要求「移出自选」时调用。"""
    from server.memory import working

    global _LAST_SUCCESS
    codes = _norm_symbols(symbols if symbols is not None else symbol)
    if not codes:
        return ToolResult(
            data={"ok": False, "error": "missing symbols", "removed": []},
            summary="remove_watchlist 缺少股票代码",
            source="plugin.classification.remove_watchlist",
            data_asof=_now(),
        )
    removed: list[str] = []
    for code in codes:
        ok = _run_async(working.delete_watchlist, code)
        if ok:
            removed.append(code)
    _LAST_SUCCESS = _now()
    return ToolResult(
        data={"ok": True, "removed": removed, "count": len(removed)},
        summary=(
            f"已移出自选 {len(removed)} 只：{', '.join(removed)}"
            if removed
            else "自选中未找到指定代码"
        ),
        source="plugin.classification.remove_watchlist",
        data_asof=_LAST_SUCCESS,
    )


class ClassificationPlugin(AlphaFlowPlugin):
    spec = PluginSpec(
        name="classification",
        version="0.1.0",
        category="data",
        description="行业之上的板块(boards)与自定义标签(tags)",
        env_keys=[],
        status="active",
    )

    def tools(self) -> list[Tool]:
        return [
            Tool(
                name="query_boards",
                description="查询板块清单（概念/地域/风格），含成员数。",
                parameters={
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "description": "concept|region|style，可空"},
                        "keyword": {"type": "string"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="query_board_members",
                description="查询板块成分股；可再联动 screen_stocks 筛选。",
                parameters={
                    "type": "object",
                    "properties": {
                        "board": {"type": "string", "description": "板块名称或 id"},
                        "limit": {"type": "integer", "default": 200},
                    },
                    "required": ["board"],
                },
            ),
            Tool(
                name="assign_tag",
                description=(
                    "批量为股票打自定义标签；标签不存在则自动创建。"
                    "reason 须引用分析卡片 ID。单标签超过 200 只拒绝。"
                ),
                scope="write_db",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbols": {"type": "array", "items": {"type": "string"}},
                        "tag": {"type": "string"},
                        "reason": {"type": "string"},
                        "created_by": {"type": "string", "default": "agent"},
                    },
                    "required": ["symbols", "tag"],
                },
            ),
            Tool(
                name="remove_tag",
                description="批量移除股票上的标签。",
                scope="write_db",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbols": {"type": "array", "items": {"type": "string"}},
                        "tag": {"type": "string"},
                    },
                    "required": ["symbols", "tag"],
                },
            ),
            Tool(
                name="query_tags",
                description="列出全部自定义标签及成员数。",
                parameters={"type": "object", "properties": {}, "required": []},
            ),
            Tool(
                name="query_by_tag",
                description="按标签查询全部成员股票。",
                parameters={
                    "type": "object",
                    "properties": {"tag": {"type": "string"}},
                    "required": ["tag"],
                },
            ),
            Tool(
                name="add_watchlist",
                description=(
                    "将股票加入用户自选。仅当用户明确说「加入自选/加自选/加到自选」时调用；"
                    "禁止因分析、摘要、选股结果自动加入。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "symbols": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "股票代码列表",
                        },
                        "symbol": {"type": "string", "description": "单只代码（与 symbols 二选一）"},
                        "name": {"type": "string"},
                        "notes": {"type": "string"},
                    },
                    "required": [],
                },
            ),
            Tool(
                name="remove_watchlist",
                description="将股票移出用户自选。仅当用户明确要求移出/删除自选时调用。",
                parameters={
                    "type": "object",
                    "properties": {
                        "symbols": {"type": "array", "items": {"type": "string"}},
                        "symbol": {"type": "string"},
                    },
                    "required": [],
                },
            ),
        ]

    def handlers(self) -> dict[str, ToolHandler]:
        return {
            "query_boards": query_boards,
            "query_board_members": query_board_members,
            "assign_tag": assign_tag,
            "remove_tag": remove_tag,
            "query_tags": query_tags,
            "query_by_tag": query_by_tag,
            "add_watchlist": add_watchlist,
            "remove_watchlist": remove_watchlist,
        }

    def healthcheck(self) -> bool:
        return True

    def freshness(self) -> FreshnessReport:
        return FreshnessReport(
            source="plugin.classification",
            category="data",
            last_success_at=_LAST_SUCCESS,
            last_data_asof=_LAST_SUCCESS,
            status="fresh" if _LAST_SUCCESS else "n/a",
            detail="boards+tags PG；图谱 Concept BELONGS_TO",
        )
