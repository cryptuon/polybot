"""Market taker fee schedule persists and old databases migrate (issue #2)."""

import sqlite3
from pathlib import Path

from polybot.db.sqlite_store import SCHEMA, SQLiteStore
from polybot.models.market import Market
from polybot.services.scanner import ScannerService


def _market(**kw: object) -> Market:
    return Market(id="c1", question="q", outcome_yes_token="y", outcome_no_token="n", **kw)


async def test_fee_schedule_round_trips(tmp_path: Path) -> None:
    store = SQLiteStore(db_path=tmp_path / "state.db")
    await store.connect()
    try:
        await store.save_market(_market(fee_rate=0.05, fee_exponent=1.0))
        got = await store.get_market("c1")
        assert got is not None
        assert (got.fee_rate, got.fee_exponent) == (0.05, 1.0)
    finally:
        await store.close()


async def test_existing_database_gains_fee_columns(tmp_path: Path) -> None:
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    # Markets table as it existed before the fee columns were added
    old_schema = SCHEMA.replace("    fee_rate REAL,\n    fee_exponent REAL,\n", "")
    assert old_schema != SCHEMA
    conn.executescript(old_schema)
    conn.commit()
    conn.close()

    store = SQLiteStore(db_path=db)
    await store.connect()
    await store.close()

    cols = {r[1] for r in sqlite3.connect(db).execute("PRAGMA table_info(markets)")}
    assert {"fee_rate", "fee_exponent"} <= cols


def test_scanner_parses_gamma_fee_schedule() -> None:
    scanner = ScannerService()
    base = {"conditionId": "c1", "question": "q", "clobTokenIds": '["y", "n"]'}

    m = scanner._parse_market(
        {**base, "feesEnabled": True, "feeSchedule": {"rate": 0.05, "exponent": 1}}
    )
    assert m is not None and (m.fee_rate, m.fee_exponent) == (0.05, 1.0)

    m = scanner._parse_market({**base, "feesEnabled": False, "feeSchedule": None})
    assert m is not None and m.fee_rate == 0.0

    m = scanner._parse_market(base)  # nothing known -> fall back to configured rate
    assert m is not None and m.fee_rate is None
