"""Knowledge graph helpers → Neo4j (MERGE-only writes)."""

from __future__ import annotations

import re
from typing import Any

from server.storage.neo4j import NODE_LABELS, get_neo4j_driver

REL_TYPES = (
    "BELONGS_TO",
    "SUPPLIES",
    "HOLDS",
    "RELATED_EVENT",
    "MENTIONED_IN",
    "ABOUT",
    "PUBLISHED",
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


def overview(*, limit: int = 60, rel_filter: list[str] | None = None) -> dict[str, Any]:
    driver = get_neo4j_driver()
    params: dict[str, Any] = {"limit": limit}
    where = ""
    if rel_filter:
        where = "WHERE type(r) IN $rels"
        params["rels"] = rel_filter
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    with driver.session() as session:
        records = session.run(
            f"""
            MATCH (a)-[r]->(b)
            {where}
            RETURN elementId(a) AS aid, a.name AS aname, labels(a) AS alabels,
                   elementId(b) AS bid, b.name AS bname, labels(b) AS blabels,
                   elementId(r) AS rid, type(r) AS rtype
            LIMIT $limit
            """,
            **params,
        )
        for rec in records:
            for nid, nname, labs in (
                (str(rec["aid"]), rec["aname"], rec["alabels"]),
                (str(rec["bid"]), rec["bname"], rec["blabels"]),
            ):
                nodes[nid] = {"id": nid, "name": nname, "label": (labs or ["Concept"])[0]}
            edges.append(
                {
                    "id": str(rec["rid"]),
                    "source": str(rec["aid"]),
                    "target": str(rec["bid"]),
                    "type": rec["rtype"],
                }
            )
        if not nodes:
            alone = session.run(
                """
                MATCH (n)
                RETURN elementId(n) AS id, n.name AS name, labels(n) AS labs
                LIMIT $limit
                """,
                limit=limit,
            )
            for rec in alone:
                nodes[str(rec["id"])] = {
                    "id": str(rec["id"]),
                    "name": rec["name"],
                    "label": (rec["labs"] or ["Concept"])[0],
                }
    return {"nodes": list(nodes.values()), "edges": edges, "stats": stats()}


def neighborhood(
    name: str,
    *,
    rel_filter: list[str] | None = None,
    limit: int = 80,
) -> dict[str, Any]:
    """1-hop neighborhood for force-directed viz; edge.type = relationship label text."""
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
            MATCH (seed {name: $name})
            RETURN elementId(seed) AS id, seed.name AS name, labels(seed) AS labs
            LIMIT 1
            """,
            name=name,
        ).single()
        if not seed:
            return overview(limit=limit, rel_filter=rel_filter)
        nodes[str(seed["id"])] = {
            "id": str(seed["id"]),
            "name": seed["name"],
            "label": (seed["labs"] or ["Concept"])[0],
        }
        records = session.run(
            f"""
            MATCH (a {{name: $name}})-[r]-(b)
            WHERE true {rel_clause}
            RETURN elementId(a) AS aid, a.name AS aname, labels(a) AS alabels,
                   elementId(b) AS bid, b.name AS bname, labels(b) AS blabels,
                   elementId(r) AS rid, type(r) AS rtype
            LIMIT $limit
            """,
            **params,
        )
        for rec in records:
            for nid, nname, labs in (
                (str(rec["aid"]), rec["aname"], rec["alabels"]),
                (str(rec["bid"]), rec["bname"], rec["blabels"]),
            ):
                nodes[nid] = {"id": nid, "name": nname, "label": (labs or ["Concept"])[0]}
            edges.append(
                {
                    "id": str(rec["rid"]),
                    "source": str(rec["aid"]),
                    "target": str(rec["bid"]),
                    "type": rec["rtype"],
                }
            )
    return {"nodes": list(nodes.values()), "edges": edges, "stats": stats()}


def expand_node(node_id: str, *, limit: int = 40) -> dict[str, Any]:
    driver = get_neo4j_driver()
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    with driver.session() as session:
        records = session.run(
            """
            MATCH (a)-[r]-(b)
            WHERE elementId(a) = $nid
            RETURN elementId(a) AS aid, a.name AS aname, labels(a) AS alabels,
                   elementId(b) AS bid, b.name AS bname, labels(b) AS blabels,
                   elementId(r) AS rid, type(r) AS rtype
            LIMIT $limit
            """,
            nid=node_id,
            limit=limit,
        )
        for rec in records:
            for nid, nname, labs in (
                (str(rec["aid"]), rec["aname"], rec["alabels"]),
                (str(rec["bid"]), rec["bname"], rec["blabels"]),
            ):
                nodes[nid] = {"id": nid, "name": nname, "label": (labs or ["Concept"])[0]}
            edges.append(
                {
                    "id": str(rec["rid"]),
                    "source": str(rec["aid"]),
                    "target": str(rec["bid"]),
                    "type": rec["rtype"],
                }
            )
    return {"nodes": list(nodes.values()), "edges": edges}


def shortest_path(name_a: str, name_b: str, *, max_depth: int = 4) -> dict[str, Any]:
    driver = get_neo4j_driver()
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    with driver.session() as session:
        records = session.run(
            f"""
            MATCH (a {{name: $a}}), (b {{name: $b}}),
                  p = shortestPath((a)-[*1..{max_depth}]-(b))
            WITH relationships(p) AS rs, nodes(p) AS ns
            WHERE size(rs) > 0
            UNWIND range(0, size(rs)-1) AS i
            WITH ns[i] AS a, rs[i] AS r, ns[i+1] AS b
            RETURN elementId(a) AS aid, a.name AS aname, labels(a) AS alabels,
                   elementId(b) AS bid, b.name AS bname, labels(b) AS blabels,
                   elementId(r) AS rid, type(r) AS rtype
            """,
            a=name_a,
            b=name_b,
        )
        for row in records:
            for nid, nname, labs in (
                (str(row["aid"]), row["aname"], row["alabels"]),
                (str(row["bid"]), row["bname"], row["blabels"]),
            ):
                nodes[nid] = {"id": nid, "name": nname, "label": (labs or ["Concept"])[0]}
            edges.append(
                {
                    "id": str(row["rid"]),
                    "source": str(row["aid"]),
                    "target": str(row["bid"]),
                    "type": row["rtype"],
                }
            )
    return {"nodes": list(nodes.values()), "edges": edges, "found": bool(edges or nodes)}


def search_entities(q: str, *, limit: int = 20) -> list[dict[str, Any]]:
    driver = get_neo4j_driver()
    with driver.session() as session:
        rows = session.run(
            """
            MATCH (n)
            WHERE toLower(coalesce(n.name, '')) CONTAINS toLower($q)
            RETURN elementId(n) AS id, n.name AS name, labels(n) AS labs
            LIMIT $limit
            """,
            q=q,
            limit=limit,
        )
        return [
            {"id": str(r["id"]), "name": r["name"], "label": (r["labs"] or ["Concept"])[0]}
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
