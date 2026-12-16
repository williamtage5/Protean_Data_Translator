"""Read raw DDB CFFEX depth snapshot records from a Swordfish .sfdump cache via FICC Python 3.11."""

import json
import subprocess

FICC_PYTHON = r"D:\申万宏源项目包\202611\FICC_backtest\ficc-local-backtest-20261203\ficc-local-backtest-20261203\.venv\Scripts\python.exe"
DEFAULT_SFDUMP = r"D:\ficc_backtest_demo_work\cache\dump\snapshot\20261123\CFFEX\TL2612.CFFEX\all__all.sfdump"

_CHILD = r"""
import json, math, sys
from pathlib import Path
import numpy as np
import pandas as pd
import swordfish as sf
from finonelib_ficc_trading_backtester.worker import load_swordfish_table

def clean(v):
    if v is None:
        return None
    if isinstance(v, (np.ndarray, list, tuple)):
        return [clean(x) for x in v]
    if hasattr(v, "to_list") and callable(v.to_list):
        return [clean(x) for x in v.to_list()]
    if hasattr(v, "tolist") and callable(v.tolist):
        return clean(v.tolist())
    if type(v).__name__ == "Vector":
        return [clean(x) for x in list(v)]
    if isinstance(v, pd.Timestamp):
        return None if pd.isna(v) else v.isoformat()
    if isinstance(v, np.integer):
        return int(v)
    if isinstance(v, (np.floating, float)):
        return None if (math.isnan(float(v)) or math.isinf(float(v))) else float(v)
    if isinstance(v, (np.bool_, bool)):
        return bool(v)
    try:
        if pd.isna(v):
            return None
    except Exception:
        pass
    return v

path = Path(sys.argv[1])
offset = int(sys.argv[2])
limit = int(sys.argv[3])
df = load_swordfish_table(path).to_pandas()
sample = df.iloc[offset : offset + limit] if len(df) > offset else df.head(limit)
rows = [{col: clean(row[col]) for col in df.columns} for _, row in sample.iterrows()]
print("DDB_ROWS:" + json.dumps(rows, ensure_ascii=False))
"""

_DRIVER = r"""
import subprocess, sys, tempfile
from pathlib import Path
from finonelib_ficc_trading_backtester.config import normalize_runner_config
from finonelib_ficc_trading_backtester.process import worker_env

child_code, sfdump, offset, limit = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4]
with tempfile.TemporaryDirectory() as d:
    root = Path(d)
    (root / "dummy.py").write_text("", encoding="utf-8")
    cfg = {
        "backTestInfoModel": {
            "STRATEGY_NAME": "ddb_fetch",
            "STRATEGY_FILE": str(root / "dummy.py"),
            "STUDIO_DB": str(root / "studio.db"),
            "CSV_OUTPUT_PATH": str(root / "out"),
            "STRATEGY_OUTPUT": str(root / "out"),
            "SYMBOLS": [{"WITHOUT_TIME": ["TL2612.CFFEX"], "WITH_TIME": []}],
            "DATA_TYPE": {"OHLC": [], "USE_ORDER_BOOK": True, "USE_TRADE": False},
            "BACKTEST": {
                "START_TIME": "2026-11-23 09:30:00",
                "END_TIME": "2026-11-23 09:35:00",
                "OUTPUT_REPORT": False,
                "PERFORMANCE": {"cash_balance": 1000000, "total_pnl": True},
                "BACKTEST_PATTERN": {"PATTERN_NAME": "ORDERBOOK", "PATTERN_PARAMS": {"slippage": 0, "miss_ratio": 0}},
            },
            "FICC_CONFIG": {"LATENCY": 0},
            "PARALLEL": {"MODE": "none", "MAX_WORKERS": 1},
        }
    }
    normalized = normalize_runner_config(cfg, strategy_cls=None)
    work_dir = root / "worker"
    env = worker_env(normalized, work_dir=work_dir, worker_id="ddb-fetch", port_offset=0)
    proc = subprocess.run([sys.executable, "-c", child_code, sfdump, offset, limit],
                          cwd=str(work_dir), env=env, capture_output=True, text=True, encoding="utf-8", errors="replace")
    print(proc.stdout)
    if proc.returncode != 0:
        raise SystemExit(proc.stderr or proc.returncode)
"""


def fetch_data(sfdump_path=DEFAULT_SFDUMP, offset=100, limit=5, ficc_python=FICC_PYTHON):
    offset, limit = int(offset), int(limit)
    if offset < 0 or limit < 1:
        raise ValueError("offset must be non-negative and limit must be positive")
    proc = subprocess.run(
        [ficc_python, "-c", _DRIVER, _CHILD, str(sfdump_path), str(int(offset)), str(int(limit))],
        capture_output=True, text=True, encoding="utf-8", errors="replace", check=True,
    )
    for line in proc.stdout.splitlines():
        if line.startswith("DDB_ROWS:"):
            return json.loads(line[len("DDB_ROWS:"):])
    raise RuntimeError("No DDB_ROWS returned from swordfish dump reader")
