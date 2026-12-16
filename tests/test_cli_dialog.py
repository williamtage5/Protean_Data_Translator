import io
import json
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError

import pytest

from data_translator import Translator
from data_translator.dialog import run_conversion_dialog, run_intake_dialog
from data_translator.errors import ValidationError
from data_translator.intake_agent import IntakeAgent
from data_translator.relay import OpenAICompatibleProvider
from data_translator.runtime import translate
from data_translator.storage import write_json


INPUT_FORMAT = "demo.rates.quote@1"
OUTPUT_FORMAT = "demo.ddb.quote@1"

INPUT_FETCH_CODE = """
def fetch_data(limit=2):
    rows = [
        {"bond_code": "240011.IB", "trade_date": "2026-12-15", "yield_pct": "2.155", "vol_wan": 500},
        {"bond_code": "240004.IB", "trade_date": "2026-12-15", "yield_pct": "2.310", "vol_wan": 300},
    ]
    return rows[:limit]
""".lstrip()

OUTPUT_FETCH_CODE = """
def fetch_data(limit=2):
    rows = [
        {"symbol": "240011.IB", "date": "20261215", "ytm": 2.155, "volume": 5000000},
        {"symbol": "240004.IB", "date": "20261215", "ytm": 2.31, "volume": 3000000},
    ]
    return rows[:limit]
""".lstrip()

CONVERTER_CODE = """
def convert(record):
    return {
        "symbol": str(record["bond_code"]),
        "date": str(record["trade_date"]).replace("-", ""),
        "ytm": float(record["yield_pct"]),
        "volume": int(record["vol_wan"]) * 10000,
    }
""".lstrip()

PAIRED_EVIDENCE = [
    {
        "input": {"bond_code": "240011.IB", "trade_date": "2026-12-15", "yield_pct": "2.155", "vol_wan": 500},
        "output": {"symbol": "240011.IB", "date": "20261215", "ytm": 2.155, "volume": 5000000},
    },
    {
        "input": {"bond_code": "240004.IB", "trade_date": "2026-12-15", "yield_pct": "2.310", "vol_wan": 300},
        "output": {"symbol": "240004.IB", "date": "20261215", "ytm": 2.31, "volume": 3000000},
    },
]


def _setup_workspace(tmp_path):
    project = Path(__file__).resolve().parents[1]
    shutil.copytree(project / ".agents", tmp_path / ".agents")
    batch = tmp_path / "inbox/pending/rates_to_ddb_quote"
    (batch / "materials").mkdir(parents=True)
    (batch / "需求.md").write_text(
        "整理输入格式 demo.rates.quote@1 和输出格式 demo.ddb.quote@1 的样例与取数脚本，均需实测取数。",
        encoding="utf-8",
    )
    write_json(batch / "materials/rates_sample.json", PAIRED_EVIDENCE[0]["input"])
    write_json(batch / "materials/ddb_sample.json", PAIRED_EVIDENCE[0]["output"])
    (batch / "materials/fetch_rates.py").write_text(INPUT_FETCH_CODE, encoding="utf-8")
    (batch / "materials/fetch_ddb.py").write_text(OUTPUT_FETCH_CODE, encoding="utf-8")
    return batch


def test_end_to_end_sample_and_fetch_pipeline_via_cli_dialogs(tmp_path):
    """Full pipeline: Intake CLI dialog (input+output sample & fetch) -> Conversion CLI dialog -> Runtime translate."""
    _setup_workspace(tmp_path)

    class IntakeProvider:
        def propose(self, instructions, context):
            if not context["user_replies"]:
                return {"status": "needs_input", "questions": ["请确认取数实测的默认 limit 参数。"]}
            assert "limit=2" in context["user_replies"][-1]["text"]
            return {
                "status": "candidate",
                "mapping": ["登记 Rates 行情输入格式与 DDB 行情输出格式，并绑定可复现的取数脚本"],
                "code": json.dumps({
                    "require_fetch": True,
                    "formats": [
                        {
                            "id": INPUT_FORMAT,
                            "description": "Rates 债券行情输入",
                            "samples": ["materials/rates_sample.json"],
                            "fetch": {
                                "code": INPUT_FETCH_CODE,
                                "function": "fetch_data",
                                "parameters": {"limit": 2},
                                "environment": "Python 3.12 local",
                            },
                        },
                        {
                            "id": OUTPUT_FORMAT,
                            "description": "DDB 债券行情输出",
                            "samples": ["materials/ddb_sample.json"],
                            "fetch": {
                                "code": OUTPUT_FETCH_CODE,
                                "function": "fetch_data",
                                "parameters": {"limit": 2},
                                "environment": "Python 3.12 local",
                            },
                        },
                    ],
                }),
            }

    intake_inputs = iter(["默认 limit=2 即可", "/plan", "/code", "/approve", "y"])
    intake_logs = []
    intake_result = run_intake_dialog(
        IntakeAgent(tmp_path, IntakeProvider()),
        "rates_to_ddb_quote",
        input_fn=lambda prompt="": next(intake_inputs),
        output_fn=intake_logs.append,
    )
    assert intake_result["status"] == "published"
    assert intake_result["archived"] is True
    assert set(intake_result["formats"]) == {INPUT_FORMAT, OUTPUT_FORMAT}

    # Verify both registered formats have verified fetch recipes
    agent = IntakeAgent(tmp_path)
    catalog = agent.library.catalog()
    assert catalog[INPUT_FORMAT]["fetch"]["verified_at"]
    assert catalog[OUTPUT_FORMAT]["fetch"]["verified_at"]

    # Stage 2: Conversion CLI dialog uses live sampling from the verified fetch + user reply + /evidence
    evidence_file = tmp_path / "pairs.json"
    write_json(evidence_file, PAIRED_EVIDENCE)

    class ConversionProvider:
        def __init__(self):
            self.calls = 0

        def propose(self, instructions, context):
            self.calls += 1
            if self.calls == 1:
                return {"status": "sample", "format": INPUT_FORMAT}
            if not context["user_clarification"]:
                assert len(context["live_samples"]) == 1
                assert context["live_samples"][0]["format"] == INPUT_FORMAT
                return {"status": "needs_input", "questions": ["vol_wan 转为 volume 是否乘以 10000？"]}
            if not context["paired_examples"]:
                return {"status": "needs_input", "questions": ["请补充配对样例以便试转验证。"]}
            assert "乘以 10000" in context["user_clarification"]
            assert len(context["paired_examples"]) == 2
            return {
                "status": "candidate",
                "name": "rates_quote_to_ddb_quote",
                "mapping": [
                    "bond_code -> symbol",
                    "trade_date (YYYY-MM-DD) -> date (YYYYMMDD)",
                    "yield_pct (str) -> ytm (float)",
                    "vol_wan (int) * 10000 -> volume (int)",
                ],
                "contract": "Converts a Rates quote dict into a DDB quote dict.",
                "code": CONVERTER_CODE,
                "pairs": [],
            }

    conv_inputs = iter([
        "是的，vol_wan 乘以 10000 转为 volume，日期去掉横杠",
        f"/evidence {evidence_file}",
        "/code",
        "/preview",
        "/approve cli-tester",
    ])
    conv_logs = []
    translator = Translator(root=tmp_path, provider=ConversionProvider())
    conv_result = run_conversion_dialog(
        translator,
        INPUT_FORMAT,
        OUTPUT_FORMAT,
        input_fn=lambda prompt="": next(conv_inputs),
        output_fn=conv_logs.append,
    )
    assert conv_result["status"] == "published"
    assert conv_result["version"] == 1

    # Stage 3: Runtime translate works end-to-end on a brand-new record
    out = []
    translate(
        INPUT_FORMAT,
        OUTPUT_FORMAT,
        {"bond_code": "250001.IB", "trade_date": "2026-12-16", "yield_pct": "1.985", "vol_wan": 120},
        on_data=out.append,
        root=tmp_path,
    )
    assert out == [{"symbol": "250001.IB", "date": "20261216", "ytm": 1.985, "volume": 1200000}]


def test_two_concurrent_cli_dialog_subprocesses_interact(tmp_path):
    """Spawn two real CLI processes (organize & convert-agent) talking to a local mock relay API and interact with both."""
    _setup_workspace(tmp_path)
    write_json(tmp_path / "examples/demo_in.json", {"id": "1", "val": "abc"})
    write_json(tmp_path / "examples/demo_out.json", {"id": 1, "value": "abc"})
    write_json(tmp_path / "examples/catalog.json", {
        "demo.in@1": {"samples": ["demo_in.json"]},
        "demo.out@1": {"samples": ["demo_out.json"]},
    })

    class MockRelayHandler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(size))
            user_msg = body["messages"][1]["content"]
            payload = json.loads(user_msg)
            if "batch" in payload:
                if not payload["user_replies"]:
                    answer = {"status": "needs_input", "questions": ["整理窗口：请确认批次用途？"]}
                else:
                    answer = {"status": "needs_input", "questions": [f"整理窗口已收到：{payload['user_replies'][-1]['text']}"]}
            else:
                if not payload["user_clarification"]:
                    answer = {"status": "needs_input", "questions": ["转换窗口：请确认字段映射规则？"]}
                else:
                    answer = {"status": "needs_input", "questions": ["转换窗口已收到澄清说明"]}
            resp = json.dumps({"choices": [{"message": {"content": json.dumps(answer, ensure_ascii=False)}}]}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

    server = HTTPServer(("127.0.0.1", 0), MockRelayHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        (tmp_path / "config").mkdir(exist_ok=True)
        (tmp_path / "config/model.local.toml").write_text(
            f'[model]\nprovider = "api"\nbase_url = "http://127.0.0.1:{server.server_port}/v1"\n'
            'model = "mock-model"\napi = "chat_completions"\napi_key = "local-test-key"\n',
            encoding="utf-8",
        )

        p_intake = subprocess.Popen(
            [sys.executable, "-m", "data_translator", "--root", str(tmp_path), "organize", "rates_to_ddb_quote"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        p_convert = subprocess.Popen(
            [sys.executable, "-m", "data_translator", "--root", str(tmp_path), "convert-agent", "demo.in@1", "demo.out@1"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8",
        )

        intake_out, intake_err = p_intake.communicate("用于债券行情测试\n/exit\n", timeout=15)
        convert_out, convert_err = p_convert.communicate("按原样映射字段\n/exit\n", timeout=15)

        assert p_intake.returncode == 0, intake_err
        assert p_convert.returncode == 0, convert_err
        assert "整理 Agent (Intake)" in intake_out
        assert "整理窗口：请确认批次用途？" in intake_out
        assert "整理窗口已收到：用于债券行情测试" in intake_out
        assert "转换 Agent (Conversion)" in convert_out
        assert "转换窗口：请确认字段映射规则？" in convert_out
        assert "转换窗口已收到澄清说明" in convert_out
    finally:
        server.shutdown()
        thread.join(timeout=3)


def test_relay_surfaces_http_error_detail():
    provider = OpenAICompatibleProvider("https://relay.example/v1", "test-model", "synthetic-key")

    class FailingOpener:
        def open(self, request, *, timeout):
            body = io.BytesIO(json.dumps({
                "error": {"message": "Insufficient token quota.", "code": "pre_consume_token_quota_failed"}
            }).encode("utf-8"))
            raise HTTPError(request.full_url, 403, "Forbidden", {}, body)

    provider._opener = FailingOpener()
    with pytest.raises(ValidationError, match="HTTP 403.*Insufficient token quota"):
        provider.propose("test", {"a": 1})
