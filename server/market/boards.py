"""Board (板块) catalog: concept / region / style + membership."""

from __future__ import annotations

import hashlib
import logging
import re
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, func, select

from server.storage.db import get_session_factory
from server.storage.models import Board, BoardMember

logger = logging.getLogger(__name__)

BOARD_TYPES = ("concept", "region", "style")
TAG_TYPE_LABELS = {"concept": "概念", "region": "地域", "style": "风格"}


def _norm_symbol(symbol: str) -> str:
    m = re.search(r"(\d{6})", str(symbol or ""))
    return m.group(1) if m else str(symbol).strip()


def _board_id(name: str, board_type: str) -> str:
    raw = f"{board_type}:{name}".encode("utf-8")
    return hashlib.sha1(raw).hexdigest()[:24]


def board_to_dict(row: Board, *, member_count: int | None = None) -> dict[str, Any]:
    return {
        "id": row.id,
        "name": row.name,
        "type": row.type,
        "type_label": TAG_TYPE_LABELS.get(row.type, row.type),
        "source": row.source,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "member_count": member_count,
    }


async def list_boards(*, board_type: str | None = None, keyword: str | None = None) -> dict[str, Any]:
    factory = get_session_factory()
    async with factory() as db:
        q = select(Board)
        if board_type:
            q = q.where(Board.type == board_type)
        if keyword:
            q = q.where(Board.name.ilike(f"%{keyword.strip()}%"))
        rows = (await db.execute(q.order_by(Board.type, Board.name))).scalars().all()
        counts = dict(
            (
                await db.execute(
                    select(BoardMember.board_id, func.count())
                    .group_by(BoardMember.board_id)
                )
            ).all()
        )
        items = [board_to_dict(r, member_count=int(counts.get(r.id, 0))) for r in rows]
        return {
            "items": items,
            "count": len(items),
            "by_type": {
                t: sum(1 for x in items if x["type"] == t) for t in BOARD_TYPES
            },
        }


async def get_board_by_name(name: str, board_type: str | None = None) -> Board | None:
    factory = get_session_factory()
    async with factory() as db:
        q = select(Board).where(Board.name == name.strip())
        if board_type:
            q = q.where(Board.type == board_type)
        return (await db.execute(q.limit(1))).scalar_one_or_none()


async def list_board_members(board: str, *, limit: int = 500) -> dict[str, Any]:
    """board can be id or name."""
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Board, board)
        if row is None:
            row = (
                await db.execute(select(Board).where(Board.name == board.strip()).limit(1))
            ).scalar_one_or_none()
        if row is None:
            return {"ok": False, "error": f"板块不存在: {board}", "items": [], "count": 0}
        members = (
            await db.execute(
                select(BoardMember.symbol)
                .where(BoardMember.board_id == row.id)
                .order_by(BoardMember.symbol)
                .limit(min(limit, 2000))
            )
        ).scalars().all()
        return {
            "ok": True,
            "board": board_to_dict(row, member_count=len(members)),
            "items": [{"symbol": s} for s in members],
            "symbols": list(members),
            "count": len(members),
        }


async def symbols_for_boards(board_names: list[str]) -> set[str]:
    if not board_names:
        return set()
    factory = get_session_factory()
    async with factory() as db:
        boards = (
            await db.execute(select(Board).where(Board.name.in_([b.strip() for b in board_names])))
        ).scalars().all()
        ids = [b.id for b in boards]
        if not ids:
            return set()
        syms = (
            await db.execute(select(BoardMember.symbol).where(BoardMember.board_id.in_(ids)))
        ).scalars().all()
        return set(syms)


async def boards_for_symbol(symbol: str) -> list[dict[str, Any]]:
    code = _norm_symbol(symbol)
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(Board)
                .join(BoardMember, BoardMember.board_id == Board.id)
                .where(BoardMember.symbol == code)
                .order_by(Board.type, Board.name)
            )
        ).scalars().all()
        return [board_to_dict(r) for r in rows]


async def boards_for_symbols(symbols: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Batch boards lookup — one query for a page of symbols."""
    codes = sorted({_norm_symbol(s) for s in symbols if _norm_symbol(s)})
    out: dict[str, list[dict[str, Any]]] = {c: [] for c in codes}
    if not codes:
        return out
    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(BoardMember.symbol, Board)
                .join(Board, Board.id == BoardMember.board_id)
                .where(BoardMember.symbol.in_(codes))
                .order_by(Board.type, Board.name)
            )
        ).all()
    for sym, board in rows:
        code = _norm_symbol(str(sym))
        if code in out:
            out[code].append(board_to_dict(board))
    return out


async def upsert_board_with_members(
    *,
    name: str,
    board_type: str,
    source: str,
    symbols: list[str],
) -> dict[str, Any]:
    """Replace membership for one board; return diff stats."""
    name = name.strip()
    board_type = board_type if board_type in BOARD_TYPES else "concept"
    bid = _board_id(name, board_type)
    new_syms = sorted({_norm_symbol(s) for s in symbols if _norm_symbol(s)})
    factory = get_session_factory()
    async with factory() as db:
        row = await db.get(Board, bid)
        if row is None:
            # also match by unique name+type
            row = (
                await db.execute(
                    select(Board).where(Board.name == name, Board.type == board_type)
                )
            ).scalar_one_or_none()
        if row is None:
            row = Board(
                id=bid,
                name=name,
                type=board_type,
                source=source,
                updated_at=datetime.now(timezone.utc),
            )
            db.add(row)
            await db.flush()
        else:
            row.source = source
            row.updated_at = datetime.now(timezone.utc)

        old = set(
            (
                await db.execute(
                    select(BoardMember.symbol).where(BoardMember.board_id == row.id)
                )
            ).scalars().all()
        )
        new_set = set(new_syms)
        added = new_set - old
        removed = old - new_set
        if removed:
            await db.execute(
                delete(BoardMember).where(
                    BoardMember.board_id == row.id, BoardMember.symbol.in_(list(removed))
                )
            )
        for s in added:
            db.add(BoardMember(board_id=row.id, symbol=s))
        await db.commit()
        return {
            "board_id": row.id,
            "name": name,
            "type": board_type,
            "added": len(added),
            "removed": len(removed),
            "members": len(new_set),
            "added_symbols": sorted(added)[:20],
            "removed_symbols": sorted(removed)[:20],
        }


async def replace_style_boards(style_map: dict[str, list[str]], *, source: str = "rule") -> dict[str, Any]:
    diffs = []
    for name, syms in style_map.items():
        diffs.append(
            await upsert_board_with_members(
                name=name, board_type="style", source=source, symbols=syms
            )
        )
    return {"count": len(diffs), "diffs": diffs}


def _fetch_ths_concept_cons_html(code: str, *, max_rows: int = 10) -> list[str]:
    """Best-effort THS HTML first-page constituents (ajax pages often 403)."""
    import re

    import requests
    from bs4 import BeautifulSoup

    try:
        from akshare.datasets import get_ths_js
        import py_mini_racer

        js = py_mini_racer.MiniRacer()
        js.eval(open(get_ths_js("ths.js"), encoding="utf-8").read())
        v = js.call("v")
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Cookie": f"v={v}",
        }
        url = f"https://q.10jqka.com.cn/gn/detail/code/{code}/"
        r = requests.get(url, headers=headers, timeout=20)
        r.raise_for_status()
        soup = BeautifulSoup(r.text, "lxml")
        table = soup.find("table", class_="m-table")
        if table is None:
            return []
        syms: list[str] = []
        for tr in table.find_all("tr")[1:]:
            tds = tr.find_all("td")
            if len(tds) < 2:
                continue
            m = re.search(r"(\d{6})", tds[1].get_text(strip=True))
            if m:
                syms.append(m.group(1))
            if len(syms) >= max_rows:
                break
        return syms
    except Exception as exc:  # noqa: BLE001
        logger.info("ths html cons soft-fail code=%s: %s", code, exc)
        return []


def fetch_concept_boards_external() -> dict[str, Any]:
    """THS names preferred for catalog; EM provides full constituents (union).

    Current akshare has no ``stock_board_concept_cons_ths`` — THS members fall back
    to HTML first-page scrape (partial) + EM full lists. Degraded flag is set when
    THS cannot supply full constituents.
    """
    import akshare as ak

    status: dict[str, Any] = {"ths": "pending", "em": "pending"}
    by_name: dict[str, dict[str, Any]] = {}
    ths_code_by_name: dict[str, str] = {}

    # --- 同花顺：清单（名称+code）---
    try:
        ths = ak.stock_board_concept_name_ths()
        if ths is not None and not ths.empty:
            name_col = "name" if "name" in ths.columns else ("名称" if "名称" in ths.columns else ths.columns[0])
            code_col = "code" if "code" in ths.columns else None
            for _, row in ths.iterrows():
                n = str(row[name_col]).strip()
                if not n:
                    continue
                if code_col:
                    ths_code_by_name[n] = str(row[code_col]).strip()
        # Sample THS HTML members for priority names only (ajax 分页常 403)
        pri_names = [
            n
            for n in ths_code_by_name
            if any(k in n for k in ("锂", "芯片", "半导体", "人工智能", "新能源", "光伏", "机器人"))
        ][:15]
        for name in pri_names:
            code = ths_code_by_name.get(name) or ""
            syms = _fetch_ths_concept_cons_html(code) if code else []
            by_name[name] = {
                "name": name,
                "symbols": [s for s in syms if s],
                "source": "ths_html_partial" if syms else "ths_name_only",
                "ths_code": code,
            }
        status["ths"] = (
            "degraded:no_cons_api;html_partial"
            if ths_code_by_name
            else "empty"
        )
        status["ths_boards"] = len(ths_code_by_name)
        status["ths_note"] = (
            "akshare 无 stock_board_concept_cons_ths；已用名称清单+"
            "优先概念 HTML 首页部分成分；完整成分以东财为准"
        )
    except Exception as exc:  # noqa: BLE001
        status["ths"] = f"error:{exc}"
        logger.warning("ths concept list failed: %s", exc)

    # --- 东财：完整成分（并集主数据）---
    priority_kw = ("锂", "芯片", "半导体", "人工智能", "新能源车", "光伏", "储能", "机器人")
    try:
        em = ak.stock_board_concept_name_em()
        em_names: list[str] = []
        if em is not None and not em.empty:
            col = (
                "板块名称"
                if "板块名称" in em.columns
                else em.columns[1]
                if len(em.columns) > 1
                else em.columns[0]
            )
            em_names = [str(x).strip() for x in em[col].tolist() if str(x).strip()]
        # Prioritize keyword boards then fill quota
        pri = [n for n in em_names if any(k in n for k in priority_kw)]
        rest = [n for n in em_names if n not in pri]
        selected = (pri + rest)[:100]
        for name in selected:
            try:
                cons = ak.stock_board_concept_cons_em(symbol=name)
                syms: list[str] = []
                if cons is not None and not cons.empty:
                    ccol = "代码" if "代码" in cons.columns else cons.columns[0]
                    syms = [_norm_symbol(x) for x in cons[ccol].tolist()]
                syms = [s for s in syms if s]
                existing = by_name.get(name)
                if existing:
                    merged = sorted(set(existing["symbols"]) | set(syms))
                    existing["symbols"] = merged
                    existing["source"] = f"{existing['source']}+em"
                else:
                    # fuzzy: attach to THS alias if only one close match
                    by_name[name] = {"name": name, "symbols": syms, "source": "em"}
            except Exception as exc:  # noqa: BLE001
                logger.info("em cons soft-fail %s: %s", name, exc)
        # Merge THS↔EM same board by exact name already handled; alias 锂电池→锂电池概念
        for ths_name, payload in list(by_name.items()):
            if payload.get("source", "").startswith("ths") and not any(
                s in str(payload.get("source")) for s in ("+em",)
            ):
                # find EM twin
                for em_n, em_p in list(by_name.items()):
                    if em_n == ths_name:
                        continue
                    if "em" in str(em_p.get("source")) and (
                        em_n == ths_name
                        or em_n.replace("概念", "") == ths_name.replace("概念", "")
                        or ths_name in em_n
                        or em_n in ths_name
                    ):
                        merged = sorted(set(payload["symbols"]) | set(em_p["symbols"]))
                        em_p["symbols"] = merged
                        em_p["source"] = f"ths+em"
                        # drop thin ths-only duplicate if different key
                        if ths_name != em_n and len(payload["symbols"]) <= len(em_p["symbols"]):
                            # keep both names pointing — rename ths entry to share members
                            payload["symbols"] = list(em_p["symbols"])
                            payload["source"] = "ths+em_alias"
                        break
        status["em"] = "ok"
        status["em_boards"] = len(em_names)
        status["em_synced"] = len(selected)
    except Exception as exc:  # noqa: BLE001
        status["em"] = f"error:{exc}"
        logger.warning("em concept list failed: %s", exc)

    ths_ok = str(status.get("ths", "")).startswith("ok") or str(status.get("ths", "")).startswith(
        "degraded"
    )
    em_ok = str(status.get("em", "")).startswith("ok")
    # Degraded whenever THS cannot provide full cons API (expected) or either source fails hard
    degraded = (not ths_ok) or str(status.get("ths", "")).startswith("degraded") or (not em_ok)
    if em_ok and str(status.get("ths", "")).startswith("degraded"):
        source_label = "东财为主（同花顺降级：无成分接口）"
    elif ths_ok and em_ok:
        source_label = "同花顺+东财"
    elif em_ok:
        source_label = "东财"
    elif ths_ok:
        source_label = "同花顺（部分）"
    else:
        source_label = "不可用"

    return {
        "boards": [b for b in by_name.values() if b.get("symbols")],
        "status": status,
        "degraded": degraded,
        "source_label": source_label,
    }


def build_style_boards_from_symbols(symbols: list[str]) -> dict[str, list[str]]:
    """Rule-based style boards from A-share codes."""
    out: dict[str, list[str]] = {
        "创业板": [],
        "科创板": [],
        "北交所": [],
        "主板": [],
        "ST板块": [],
        "融资融券": [],  # filled when margin list available; else code heuristic skip
    }
    for s in symbols:
        code = _norm_symbol(s)
        if not code:
            continue
        if code.startswith(("300", "301")):
            out["创业板"].append(code)
        elif code.startswith(("688", "689")):
            out["科创板"].append(code)
        elif code.startswith(("8", "4")):
            out["北交所"].append(code)
        elif code.startswith(("60", "00")):
            out["主板"].append(code)
    # ST: need names from snapshots — caller may enrich
    return out


async def sync_boards_job() -> dict[str, Any]:
    """Full refresh concept boards + style boards; push-ready summary."""
    from server.memory import graph as graph_mem
    from server.storage.models import StockSnapshot

    external = fetch_concept_boards_external()
    concept_diffs: list[dict[str, Any]] = []
    for b in external.get("boards") or []:
        if not b.get("symbols"):
            continue
        diff = await upsert_board_with_members(
            name=b["name"],
            board_type="concept",
            source=str(b.get("source") or "external"),
            symbols=list(b["symbols"]),
        )
        concept_diffs.append(diff)
        # Neo4j: Concept node + BELONGS_TO from Company
        try:
            graph_mem.merge_node(
                "Concept",
                b["name"],
                {"board_type": "concept", "source": b.get("source")},
            )
            for sym in list(b["symbols"])[:400]:
                graph_mem.merge_node("Company", sym, {"symbol": sym})
                graph_mem.merge_rel(
                    "Company",
                    sym,
                    "BELONGS_TO",
                    "Concept",
                    b["name"],
                    {"board_type": "concept"},
                )
        except Exception as gexc:  # noqa: BLE001
            logger.info("graph board sync soft-fail %s: %s", b["name"], gexc)

    # Style boards from snapshot universe
    factory = get_session_factory()
    async with factory() as db:
        rows = (await db.execute(select(StockSnapshot.symbol, StockSnapshot.name))).all()
    symbols = [r[0] for r in rows]
    style_map = build_style_boards_from_symbols(symbols)
    # ST by name
    st_syms = [
        _norm_symbol(r[0])
        for r in rows
        if r[1] and ("ST" in str(r[1]).upper())
    ]
    style_map["ST板块"] = st_syms
    style_diffs = await replace_style_boards(style_map, source="rule")
    for d in style_diffs.get("diffs") or []:
        try:
            name = d["name"]
            graph_mem.merge_node("Concept", name, {"board_type": "style", "source": "rule"})
            mem = await list_board_members(name)
            for it in (mem.get("items") or [])[:500]:
                sym = it["symbol"]
                graph_mem.merge_node("Company", sym, {"symbol": sym})
                graph_mem.merge_rel(
                    "Company", sym, "BELONGS_TO", "Concept", name, {"board_type": "style"}
                )
        except Exception as gexc:  # noqa: BLE001
            logger.info("graph style soft-fail: %s", gexc)

    # Region boards: placeholder until EM registration-place map recovers
    region_note = "地域板块待东财注册地映射恢复后写入"

    listed = await list_boards()
    concept_n = listed["by_type"].get("concept", 0)
    member_n = sum(int(x.get("member_count") or 0) for x in listed["items"])
    added = sum(d.get("added", 0) for d in concept_diffs)
    removed = sum(d.get("removed", 0) for d in concept_diffs)

    return {
        "ok": True,
        "degraded": bool(external.get("degraded")),
        "source_label": external.get("source_label"),
        "source_status": external.get("status"),
        "concept_boards": concept_n,
        "style_boards": listed["by_type"].get("style", 0),
        "memberships": member_n,
        "diff": {"added": added, "removed": removed, "boards_touched": len(concept_diffs)},
        "region_note": region_note,
        "boards_total": listed["count"],
    }
