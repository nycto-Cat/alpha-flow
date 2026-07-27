"""Knowledge graph helpers → Neo4j (MERGE-only writes)."""

from __future__ import annotations

import re
from typing import Any

from server.storage.neo4j import NODE_LABELS, get_neo4j_driver

REL_TYPES = (
    "BELONGS_TO",
    "SUPPLIES",
    "SUPPLIES_TO",
    "HOLDS",
    "RELATED_EVENT",
    "MENTIONED_IN",
    "ABOUT",
    "PUBLISHED",
    "DISCLOSES",
)


def merge_node(label: str, name: str, props: dict[str, Any] | None = None) -> None:
    if label not in NODE_LABELS:
        label = "Concept"
    name = (name or "").strip()
    if not name:
        return
    props = dict(props or {})
    props["name"] = name
    driver = get_neo4j_driver()
    with driver.session() as session:
        session.run(
            f"MERGE (n:{label} {{name: $name}}) SET n += $props RETURN n",
            name=name,
            props=props,
        )


def merge_rel(
    from_label: str,
    from_name: str,
    rel_type: str,
    to_label: str,
    to_name: str,
    props: dict[str, Any] | None = None,
) -> None:
    if rel_type not in REL_TYPES:
        rel_type = "RELATED_EVENT"
    if from_label not in NODE_LABELS:
        from_label = "Concept"
    if to_label not in NODE_LABELS:
        to_label = "Concept"
    props = dict(props or {})
    driver = get_neo4j_driver()
    with driver.session() as session:
        session.run(
            f"""
            MERGE (a:{from_label} {{name: $from_name}})
            MERGE (b:{to_label} {{name: $to_name}})
            MERGE (a)-[r:{rel_type}]->(b)
            SET r += $props
            """,
            from_name=from_name,
            to_name=to_name,
            props=props,
        )


def stats() -> dict[str, int]:
    driver = get_neo4j_driver()
    with driver.session() as session:
        n = session.run("MATCH (n) RETURN count(n) AS c").single()
        r = session.run("MATCH ()-[r]->() RETURN count(r) AS c").single()
        return {"nodes": int(n["c"] if n else 0), "relationships": int(r["c"] if r else 0)}


_SAMPLE_NOTE = "概览按行业分层抽样，检索或展开查看完整图谱"


def _node_payload(
    nid: str,
    name: str | None,
    labs: list[str] | None,
    symbol: str | None = None,
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "id": nid,
        "name": name,
        "label": (labs or ["Concept"])[0],
    }
    if symbol:
        out["symbol"] = str(symbol)
    return out


def _ingest_edge_row(
    nodes: dict[str, dict[str, Any]],
    edges: list[dict[str, Any]],
    rec: Any,
) -> None:
    for nid, nname, labs, sym in (
        (str(rec["aid"]), rec["aname"], rec["alabels"], rec.get("asymbol")),
        (str(rec["bid"]), rec["bname"], rec["blabels"], rec.get("bsymbol")),
    ):
        nodes[nid] = _node_payload(nid, nname, labs, sym)
    edges.append(
        {
            "id": str(rec["rid"]),
            "source": str(rec["aid"]),
            "target": str(rec["bid"]),
            "type": rec["rtype"],
        }
    )


def overview(*, limit: int = 60, rel_filter: list[str] | None = None) -> dict[str, Any]:
    driver = get_neo4j_driver()
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []

    # Filtered path: keep previous LIMIT-N relationship scan (with display names).
    if rel_filter:
        params: dict[str, Any] = {"limit": limit, "rels": rel_filter}
        with driver.session() as session:
            records = session.run(
                """
                MATCH (a)-[r]->(b)
                WHERE type(r) IN $rels
                RETURN elementId(a) AS aid,
                       COALESCE(a.display_name, a.name) AS aname,
                       labels(a) AS alabels,
                       a.symbol AS asymbol,
                       elementId(b) AS bid,
                       COALESCE(b.display_name, b.name) AS bname,
                       labels(b) AS blabels,
                       b.symbol AS bsymbol,
                       elementId(r) AS rid, type(r) AS rtype
                LIMIT $limit
                """,
                **params,
            )
            for rec in records:
                _ingest_edge_row(nodes, edges, rec)
            if not nodes:
                alone = session.run(
                    """
                    MATCH (n)
                    RETURN elementId(n) AS id,
                           COALESCE(n.display_name, n.name) AS name,
                           labels(n) AS labs,
                           n.symbol AS symbol
                    LIMIT $limit
                    """,
                    limit=limit,
                )
                for rec in alone:
                    nodes[str(rec["id"])] = _node_payload(
                        str(rec["id"]), rec["name"], rec["labs"], rec.get("symbol")
                    )
        return {"nodes": list(nodes.values()), "edges": edges, "stats": stats()}

    # Default overview: stratified Industry → Company sample (deterministic).
    with driver.session() as session:
        top_industries = list(
            session.run(
                """
                MATCH (i:Industry)<-[:BELONGS_TO]-(c:Company)
                RETURN i.name AS name, count(c) AS cnt
                ORDER BY cnt DESC
                LIMIT 12
                """
            )
        )
        for ind in top_industries:
            iname = ind["name"]
            if not iname:
                continue
            records = session.run(
                """
                MATCH (i:Industry {name: $iname})<-[r:BELONGS_TO]-(c:Company)
                WITH i, c, r
                ORDER BY coalesce(c.symbol, c.name) ASC
                LIMIT 5
                RETURN elementId(c) AS aid,
                       COALESCE(c.display_name, c.name) AS aname,
                       labels(c) AS alabels,
                       c.symbol AS asymbol,
                       elementId(i) AS bid,
                       COALESCE(i.display_name, i.name) AS bname,
                       labels(i) AS blabels,
                       i.symbol AS bsymbol,
                       elementId(r) AS rid,
                       type(r) AS rtype
                """,
                iname=iname,
            )
            for rec in records:
                _ingest_edge_row(nodes, edges, rec)
        if not nodes:
            alone = session.run(
                """
                MATCH (n)
                RETURN elementId(n) AS id,
                       COALESCE(n.display_name, n.name) AS name,
                       labels(n) AS labs,
                       n.symbol AS symbol
                LIMIT $limit
                """,
                limit=limit,
            )
            for rec in alone:
                nodes[str(rec["id"])] = _node_payload(
                    str(rec["id"]), rec["name"], rec["labs"], rec.get("symbol")
                )
            return {"nodes": list(nodes.values()), "edges": edges, "stats": stats()}

    return {
        "nodes": list(nodes.values()),
        "edges": edges,
        "stats": stats(),
        "sampled": True,
        "sample_note": _SAMPLE_NOTE,
    }


def neighborhood(
    name: str,
    *,
    rel_filter: list[str] | None = None,
    limit: int = 80,
) -> dict[str, Any]:
    """1-hop neighborhood for force-directed viz; edge.type = relationship label text.

    If the seed entity does not exist, returns an empty graph (does **not** fall back to
    global overview — that falsely implied unrelated stocks were connected).
    Seed may be matched by internal name, display_name, or symbol (code).
    """
    driver = get_neo4j_driver()
    params: dict[str, Any] = {"name": name, "limit": limit}
    rel_clause = ""
    if rel_filter:
        rel_clause = "AND type(r) IN $rels"
        params["rels"] = rel_filter
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    with driver.session() as session:
        seed = session.run(
            """
            MATCH (seed)
            WHERE seed.name = $name
               OR coalesce(seed.display_name, '') = $name
               OR coalesce(seed.symbol, '') = $name
               OR toLower(coalesce(seed.display_name, '')) CONTAINS toLower($name)
            RETURN elementId(seed) AS id,
                   COALESCE(seed.display_name, seed.name) AS name,
                   labels(seed) AS labs,
                   seed.symbol AS symbol
            ORDER BY CASE
              WHEN seed.name = $name THEN 0
              WHEN coalesce(seed.symbol, '') = $name THEN 1
              WHEN coalesce(seed.display_name, '') = $name THEN 2
              ELSE 3
            END
            LIMIT 1
            """,
            name=name,
        ).single()
        if not seed:
            return {"nodes": [], "edges": [], "stats": stats(), "seed_missing": True}
        sid = str(seed["id"])
        nodes[sid] = _node_payload(sid, seed["name"], seed["labs"], seed.get("symbol"))
        params["sid"] = sid
        records = session.run(
            f"""
            MATCH (a)-[r]-(b)
            WHERE elementId(a) = $sid {rel_clause}
            RETURN elementId(a) AS aid,
                   COALESCE(a.display_name, a.name) AS aname,
                   labels(a) AS alabels,
                   a.symbol AS asymbol,
                   elementId(b) AS bid,
                   COALESCE(b.display_name, b.name) AS bname,
                   labels(b) AS blabels,
                   b.symbol AS bsymbol,
                   elementId(r) AS rid, type(r) AS rtype
            LIMIT $limit
            """,
            **params,
        )
        for rec in records:
            _ingest_edge_row(nodes, edges, rec)
    return {"nodes": list(nodes.values()), "edges": edges, "stats": stats()}


def ensure_stock_graph(
    symbol: str,
    *,
    name: str | None = None,
    industry: str | None = None,
) -> dict[str, Any]:
    """Upsert Company node and optional BELONGS_TO Industry (from snapshot, not NLP)."""
    code = re.search(r"(\d{6})", str(symbol) or "")
    sym = code.group(1) if code else str(symbol or "").strip()
    if not sym:
        return {"ok": False}
    company = f"公司_{sym}"
    props: dict[str, Any] = {"symbol": sym}
    if name:
        props["display_name"] = str(name)[:64]
    merge_node("Company", company, props)
    wrote_ind = False
    ind = (industry or "").strip()
    if ind and ind not in ("nan", "None", "-"):
        merge_node("Industry", ind[:64])
        merge_rel(
            "Company",
            company,
            "BELONGS_TO",
            "Industry",
            ind[:64],
            {"source": "snapshot.industry"},
        )
        wrote_ind = True
    return {"ok": True, "company": company, "industry": ind if wrote_ind else None}


def _norm_industry_row(r: dict[str, Any]) -> dict[str, str] | None:
    raw_sym = str(r.get("symbol") or r.get("代码") or "").strip()
    m = re.search(r"(\d{6})", raw_sym)
    sym = m.group(1) if m else ""
    ind = str(r.get("industry") or r.get("所属行业") or "").strip()
    if not sym or not ind or ind in ("nan", "None", "-", ""):
        return None
    name = str(r.get("name") or r.get("名称") or "").strip()[:64]
    return {
        "symbol": sym,
        "company": f"公司_{sym}",
        "industry": ind[:64],
        "name": name,
    }


def sync_stock_industries(
    rows: list[dict[str, Any]] | None,
    *,
    chunk_size: int = 400,
) -> dict[str, Any]:
    """Batch upsert Company -[:BELONGS_TO]-> Industry for full A-share board.

    Idempotent MERGE; safe to call after every snapshot refresh / industry backfill.
    """
    batch_in: list[dict[str, str]] = []
    seen: set[str] = set()
    for r in rows or []:
        item = _norm_industry_row(r if isinstance(r, dict) else {})
        if not item or item["symbol"] in seen:
            continue
        seen.add(item["symbol"])
        batch_in.append(item)
    if not batch_in:
        return {"ok": True, "synced": 0, "industries": 0}

    driver = get_neo4j_driver()
    synced = 0
    industries: set[str] = set()
    cypher = """
    UNWIND $batch AS row
    MERGE (c:Company {name: row.company})
    SET c.symbol = row.symbol,
        c.display_name = CASE WHEN row.name <> '' THEN row.name ELSE c.display_name END
    WITH c, row
    OPTIONAL MATCH (c)-[old:BELONGS_TO]->(:Industry)
    DELETE old
    WITH c, row
    MERGE (i:Industry {name: row.industry})
    MERGE (c)-[r:BELONGS_TO]->(i)
    SET r.source = 'snapshot.industry',
        r.updated_at = datetime()
    RETURN count(*) AS c
    """
    with driver.session() as session:
        for i in range(0, len(batch_in), max(1, chunk_size)):
            part = batch_in[i : i + chunk_size]
            rec = session.run(cypher, batch=part).single()
            synced += int(rec["c"] if rec else len(part))
            for row in part:
                industries.add(row["industry"])
    return {
        "ok": True,
        "synced": synced,
        "companies": len(batch_in),
        "industries": len(industries),
    }


async def sync_stock_industries_from_db(*, chunk_size: int = 400) -> dict[str, Any]:
    """Load all non-empty industries from stock_snapshots and sync to Neo4j."""
    from sqlalchemy import select

    from server.storage.db import get_session_factory
    from server.storage.models import StockSnapshot

    factory = get_session_factory()
    async with factory() as db:
        rows = (
            await db.execute(
                select(
                    StockSnapshot.symbol,
                    StockSnapshot.name,
                    StockSnapshot.industry,
                ).where(StockSnapshot.industry != "")
            )
        ).all()
    payload = [
        {"symbol": s, "name": n or "", "industry": i}
        for s, n, i in rows
        if i
    ]
    return sync_stock_industries(payload, chunk_size=chunk_size)


def expand_node(node_id: str, *, limit: int = 40) -> dict[str, Any]:
    driver = get_neo4j_driver()
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    with driver.session() as session:
        records = session.run(
            """
            MATCH (a)-[r]-(b)
            WHERE elementId(a) = $nid
            RETURN elementId(a) AS aid,
                   COALESCE(a.display_name, a.name) AS aname,
                   labels(a) AS alabels,
                   a.symbol AS asymbol,
                   elementId(b) AS bid,
                   COALESCE(b.display_name, b.name) AS bname,
                   labels(b) AS blabels,
                   b.symbol AS bsymbol,
                   elementId(r) AS rid, type(r) AS rtype
            LIMIT $limit
            """,
            nid=node_id,
            limit=limit,
        )
        for rec in records:
            _ingest_edge_row(nodes, edges, rec)
    return {"nodes": list(nodes.values()), "edges": edges}


def shortest_path(name_a: str, name_b: str, *, max_depth: int = 4) -> dict[str, Any]:
    driver = get_neo4j_driver()
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    with driver.session() as session:
        records = session.run(
            f"""
            MATCH (a), (b)
            WHERE (a.name = $a OR coalesce(a.display_name, '') = $a OR coalesce(a.symbol, '') = $a)
              AND (b.name = $b OR coalesce(b.display_name, '') = $b OR coalesce(b.symbol, '') = $b)
            WITH a, b LIMIT 1
            MATCH p = shortestPath((a)-[*1..{max_depth}]-(b))
            WITH relationships(p) AS rs, nodes(p) AS ns
            WHERE size(rs) > 0
            UNWIND range(0, size(rs)-1) AS i
            WITH ns[i] AS a, rs[i] AS r, ns[i+1] AS b
            RETURN elementId(a) AS aid,
                   COALESCE(a.display_name, a.name) AS aname,
                   labels(a) AS alabels,
                   a.symbol AS asymbol,
                   elementId(b) AS bid,
                   COALESCE(b.display_name, b.name) AS bname,
                   labels(b) AS blabels,
                   b.symbol AS bsymbol,
                   elementId(r) AS rid, type(r) AS rtype
            """,
            a=name_a,
            b=name_b,
        )
        for row in records:
            _ingest_edge_row(nodes, edges, row)
    return {"nodes": list(nodes.values()), "edges": edges, "found": bool(edges or nodes)}


def search_entities(q: str, *, limit: int = 20) -> list[dict[str, Any]]:
    driver = get_neo4j_driver()
    with driver.session() as session:
        rows = session.run(
            """
            MATCH (n)
            WHERE toLower(coalesce(n.name, '')) CONTAINS toLower($q)
               OR toLower(coalesce(n.display_name, '')) CONTAINS toLower($q)
               OR coalesce(n.symbol, '') CONTAINS $q
            RETURN elementId(n) AS id,
                   COALESCE(n.display_name, n.name) AS name,
                   labels(n) AS labs,
                   n.symbol AS symbol
            LIMIT $limit
            """,
            q=q,
            limit=limit,
        )
        return [
            _node_payload(str(r["id"]), r["name"], r["labs"], r.get("symbol"))
            for r in rows
        ]


def delete_mentioned_in_by_source_prefix(prefix: str) -> dict[str, int]:
    """Delete MENTIONED_IN edges (and orphan Event nodes) whose source starts with prefix."""
    prefix = (prefix or "").strip()
    if not prefix:
        return {"relationships": 0, "events": 0}
    driver = get_neo4j_driver()
    with driver.session() as session:
        rel = session.run(
            """
            MATCH ()-[r:MENTIONED_IN]->(e)
            WHERE (r.source IS NOT NULL AND r.source STARTS WITH $prefix)
               OR (e.source IS NOT NULL AND e.source STARTS WITH $prefix)
            DELETE r
            RETURN count(*) AS c
            """,
            prefix=prefix,
        ).single()
        ev = session.run(
            """
            MATCH (e:Event)
            WHERE e.source IS NOT NULL AND e.source STARTS WITH $prefix
              AND NOT (e)<-[:MENTIONED_IN]-()
            DETACH DELETE e
            RETURN count(*) AS c
            """,
            prefix=prefix,
        ).single()
    return {
        "relationships": int(rel["c"] if rel else 0),
        "events": int(ev["c"] if ev else 0),
    }


def extract_and_write_from_text(
    text: str,
    *,
    symbols: list[str] | None = None,
    source: str | None = None,
    title: str | None = None,
) -> dict[str, Any]:
    """Heuristic entity extraction → MERGE into Neo4j."""
    symbols = [s.strip().upper() for s in (symbols or []) if s.strip()]
    for m in re.findall(r"\b(\d{6})\b", text or ""):
        if m not in symbols:
            symbols.append(m)

    wrote_nodes = 0
    wrote_rels = 0
    doc_name = (title or source or "文档")[:80]
    if source:
        merge_node("Event", doc_name, {"source": source})
        wrote_nodes += 1

    industry_hints = {
        "白酒": "白酒",
        "新能源": "新能源",
        "银行": "银行",
        "证券": "证券",
        "医药": "医药",
        "半导体": "半导体",
    }
    industries = [v for k, v in industry_hints.items() if k in (text or "")]
    for sym in symbols:
        company = f"公司_{sym}"
        merge_node("Company", company, {"symbol": sym})
        wrote_nodes += 1
        if source:
            merge_rel("Company", company, "MENTIONED_IN", "Event", doc_name, {"source": source})
            wrote_rels += 1
        for ind in industries:
            merge_node("Industry", ind)
            wrote_nodes += 1
            merge_rel("Company", company, "BELONGS_TO", "Industry", ind)
            wrote_rels += 1

    for kw in ("估值", "景气度", "现金流", "回购", "分红"):
        if kw in (text or ""):
            merge_node("Concept", kw)
            wrote_nodes += 1
            for sym in symbols[:3]:
                merge_rel("Company", f"公司_{sym}", "ABOUT", "Concept", kw)
                wrote_rels += 1

    return {"nodes": wrote_nodes, "relationships": wrote_rels, "symbols": symbols}
