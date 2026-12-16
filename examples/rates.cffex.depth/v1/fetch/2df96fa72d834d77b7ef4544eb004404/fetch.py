"""Read raw Rates CFFEX depth records from local rates_backtest_demo studio.db."""

import sqlite3
from pathlib import Path

DEFAULT_DB = r"D:\申万宏源项目包\202611\rates_backtest_demo\database\studio.db"


def fetch_data(db_path=DEFAULT_DB, instrument_id="TL2612", trading_day="2026-11-23", limit=5):
    limit = int(limit)
    if limit < 1:
        raise ValueError("limit must be positive")
    conn = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM t_market_cffex_bf_depth "
            "WHERE instrument_id = ? AND trading_day = ? "
            "AND bid_entry_list != '[]' AND ask_entry_list != '[]' AND open_price IS NOT NULL "
            "ORDER BY id LIMIT ?",
            (instrument_id, trading_day, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()
