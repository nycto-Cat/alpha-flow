"""One-shot: delete all t1_prediction analysis cards."""

from sqlalchemy import text

from server.storage.db_sync import get_sync_engine


def main() -> None:
    engine = get_sync_engine()
    with engine.begin() as conn:
        result = conn.execute(
            text("DELETE FROM analysis_cards WHERE meta->>'kind' = 't1_prediction'")
        )
        print(f"deleted {result.rowcount}")


if __name__ == "__main__":
    main()
