"""Backfill name/last/support_ma5 onto existing t1_prediction cards."""

from __future__ import annotations

import json

from sqlalchemy import text

from server.research.composite import _to_a_code, enrich_prediction_market_fields
from server.storage.db_sync import sync_session


def main() -> None:
    with sync_session() as db:
        rows = db.execute(
            text(
                """
                SELECT id, symbol, meta
                FROM analysis_cards
                WHERE meta->>'kind' = 't1_prediction'
                """
            )
        ).mappings().all()

    if not rows:
        print("no t1_prediction cards")
        return

    codes = [_to_a_code(str(r["symbol"] or "")) for r in rows]
    market = enrich_prediction_market_fields(codes)
    updated = 0
    with sync_session() as db:
        for r in rows:
            code = _to_a_code(str(r["symbol"] or ""))
            m = market.get(code) or {}
            if not m:
                continue
            meta = dict(r["meta"] or {})
            changed = False
            if m.get("name") and meta.get("name") != m["name"]:
                meta["name"] = m["name"]
                changed = True
            if m.get("last") is not None and meta.get("last") != m["last"]:
                meta["last"] = m["last"]
                changed = True
            if m.get("support_ma5") is not None and meta.get("support_ma5") != m["support_ma5"]:
                meta["support_ma5"] = m["support_ma5"]
                changed = True
            if code and r["symbol"] != code:
                db.execute(
                    text("UPDATE analysis_cards SET symbol = :sym WHERE id = :id"),
                    {"sym": code, "id": r["id"]},
                )
                changed = True
            if changed:
                db.execute(
                    text("UPDATE analysis_cards SET meta = CAST(:meta AS jsonb) WHERE id = :id"),
                    {"meta": json.dumps(meta, ensure_ascii=False), "id": r["id"]},
                )
                updated += 1
        db.commit()
    print(f"cards={len(rows)} updated={updated}")


if __name__ == "__main__":
    main()
