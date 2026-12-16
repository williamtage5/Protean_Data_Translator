import json
import shutil
from pathlib import Path

import pandas as pd
import pytest

from data_translator import Translator
from data_translator.agent_tools import AgentToolbox, inspect_data_file, run_stability_check
from data_translator.dialog import run_conversion_dialog
from data_translator.intake_agent import IntakeAgent
from data_translator.runtime import translate
from data_translator.storage import write_json


def _copy_agents(tmp_path):
    project = Path(__file__).resolve().parents[1]
    shutil.copytree(project / ".agents", tmp_path / ".agents")


def test_multi_format_excel_and_parquet_profiling_and_intake(tmp_path):
    _copy_agents(tmp_path)
    batch = tmp_path / "inbox/pending/excel_parquet_batch"
    (batch / "input").mkdir(parents=True)
    (batch / "output").mkdir(parents=True)
    (batch / "需求.md").write_text("输入为 Excel，输出为 Parquet", encoding="utf-8")

    in_xlsx = batch / "input/quotes.xlsx"
    out_pq = batch / "output/quotes.parquet"
    pd.DataFrame([{"bond": "240011.IB", "ytm": 2.15}, {"bond": "240004.IB", "ytm": 2.31}]).to_excel(in_xlsx, index=False)
    pd.DataFrame([{"symbol": "240011.IB", "yield": 2.15}, {"symbol": "240004.IB", "yield": 2.31}]).to_parquet(out_pq, index=False)

    xlsx_profile = inspect_data_file(in_xlsx, rows=2)
    assert xlsx_profile["format"] == "xlsx"
    assert xlsx_profile["columns"] == ["bond", "ytm"]
    assert len(xlsx_profile["sample_rows"]) == 2

    pq_profile = inspect_data_file(out_pq, rows=2)
    assert pq_profile["format"] == "parquet"
    assert pq_profile["columns"] == ["symbol", "yield"]

    class IntakeModel:
        def propose(self, instructions, context):
            # Model sees auto-profiled Excel & Parquet schemas even though they are binary formats!
            assert context["file_profiles"]["input/quotes.xlsx"]["columns"] == ["bond", "ytm"]
            assert context["file_profiles"]["output/quotes.parquet"]["columns"] == ["symbol", "yield"]
            return {
                "status": "candidate",
                "mapping": ["Excel 输入 + Parquet 输出自动探查入库"],
                "code": json.dumps({
                    "require_fetch": False,
                    "conversion_pair": {"source": "demo.excel@1", "target": "demo.parquet@1", "rule": "default"},
                    "formats": [
                        {"id": "demo.excel@1", "samples": ["input/quotes.xlsx"]},
                        {"id": "demo.parquet@1", "samples": ["output/quotes.parquet"]},
                    ],
                }),
            }

    agent = IntakeAgent(tmp_path, IntakeModel())
    review = agent.analyze("excel_parquet_batch")
    assert review["status"] == "pending_approval"
    pub = agent.publish("excel_parquet_batch", review["plan"], review["fetch_sources"])
    assert pub["status"] == "published"
    assert set(agent.library.format_schema("demo.excel@1")["top_level_fields"]) == {"bond", "ytm"}
    assert set(agent.library.format_schema("demo.parquet@1")["top_level_fields"]) == {"symbol", "yield"}


def test_agent_explores_and_runs_fetch_in_authorized_original_repo(tmp_path):
    _copy_agents(tmp_path)
    # Create an external "original project" repo with its own local helper module
    orig_repo = tmp_path / "external_rates_repo"
    orig_repo.mkdir()
    (orig_repo / "repo_db.py").write_text(
        "def query_live_bond():\n"
        "    return [{'bond_code': '240011.IB', 'clean_px': 101.25}]\n",
        encoding="utf-8",
    )
    # Register original repo path in references/取数项目地址.txt
    (tmp_path / "references").mkdir()
    (tmp_path / "references/取数项目地址.txt").write_text(f"源项目路径：{orig_repo}\n", encoding="utf-8")

    batch = tmp_path / "inbox/pending/repo_fetch_batch"
    (batch / "input").mkdir(parents=True)
    (batch / "需求.md").write_text("到原项目里运行 repo_db.query_live_bond 探查数据结构", encoding="utf-8")

    class ToolUsingIntakeModel:
        def __init__(self):
            self.step = 0

        def propose(self, instructions, context):
            self.step += 1
            if self.step == 1:
                assert str(orig_repo.resolve()) in context["authorized_source_dirs"]
                return {
                    "status": "tool_call",
                    "tool_name": "list_dir",
                    "tool_args": json.dumps({"path": str(orig_repo)}),
                }
            if self.step == 2:
                entries = [e["name"] for e in context["tool_history"][-1]["output"]["result"]["entries"]]
                assert "repo_db.py" in entries
                return {
                    "status": "tool_call",
                    "tool_name": "run_python",
                    "tool_args": json.dumps({
                        "cwd": str(orig_repo),
                        "code": "import json, repo_db; print(json.dumps(repo_db.query_live_bond()))",
                    }),
                }
            # Step 3: Model saw the real stdout from running in the original repo!
            last_out = context["tool_history"][-1]["output"]["result"]
            assert last_out["returncode"] == 0
            live_rows = json.loads(last_out["stdout"])
            assert live_rows == [{"bond_code": "240011.IB", "clean_px": 101.25}]
            return {
                "status": "candidate",
                "mapping": ["已在原项目目录实测取数并提取样例"],
                "code": json.dumps({
                    "require_fetch": False,
                    "formats": [{"id": "repo.live.bond@1", "sample_data": live_rows}],
                }),
            }

    stages = []
    agent = IntakeAgent(tmp_path, ToolUsingIntakeModel())
    review = agent.analyze("repo_fetch_batch", progress=stages.append)
    assert review["status"] == "pending_approval"
    assert "tool:list_dir" in stages
    assert "tool:run_python" in stages
    pub = agent.publish("repo_fetch_batch", review["plan"], review["fetch_sources"])
    assert pub["status"] == "published"
    assert "repo.live.bond@1" in agent.library.catalog()


def test_autonomous_smoke_repair_stability_hardening_and_auto_publish(tmp_path):
    _copy_agents(tmp_path)
    write_json(tmp_path / "examples/in.json", {"id": "7", "px": "100.5"})
    write_json(tmp_path / "examples/out.json", {"id": 7, "price": 100.5})
    write_json(tmp_path / "examples/catalog.json", {
        "auto.in@1": {"samples": ["in.json"]},
        "auto.out@1": {"samples": ["out.json"]},
    })
    evidence = [{"input": {"id": "7", "px": "100.5"}, "output": {"id": 7, "price": 100.5}}]

    class SelfHealingModel:
        def __init__(self):
            self.calls = 0

        def propose(self, instructions, context):
            self.calls += 1
            if self.calls == 1:
                # Round 1: fails smoke test (wrong field name)
                return {
                    "status": "candidate", "name": "auto_conv", "mapping": ["id, px"], "contract": "v1",
                    "code": "def convert(record):\n    return {'id': int(record['id']), 'px': float(record['px'])}\n",
                    "pairs": [],
                }
            if self.calls == 2:
                # Round 2: fixes smoke test, but mutates input dict in place -> caught by stability check!
                assert "differs" in context.get("validation_feedback", "")
                return {
                    "status": "candidate", "name": "auto_conv", "mapping": ["id, px"], "contract": "v2",
                    "code": "def convert(record):\n    px = record.pop('px')\n    return {'id': int(record['id']), 'price': float(px)}\n",
                    "pairs": [],
                }
            # Round 3: receives stability_feedback about mutating input -> produces clean immutable code!
            assert any("mutates" in msg for msg in context.get("stability_feedback", []))
            return {
                "status": "candidate", "name": "auto_conv", "mapping": ["id -> int, px -> float price"], "contract": "v3",
                "code": "def convert(record):\n    return {'id': int(record['id']), 'price': float(record['px'])}\n",
                "pairs": [],
            }

    model = SelfHealingModel()
    logs = []
    # auto_publish=True: runs smoke -> self-fix -> stability -> self-harden -> auto-publishes with ZERO user prompts!
    result = run_conversion_dialog(
        Translator(root=tmp_path, provider=model),
        "auto.in@1", "auto.out@1",
        evidence=evidence,
        auto_publish=True,
        input_fn=lambda _p="": pytest.fail("Should not prompt user when auto_publish succeeds"),
        output_fn=logs.append,
    )
    assert model.calls == 3
    assert result["status"] == "published"
    assert result["stability"]["passed"] is True
    assert result["stability"]["immutability_ok"] is True
    assert result["stability"]["determinism_ok"] is True

    out = []
    translate("auto.in@1", "auto.out@1", {"id": "42", "px": "99.25"}, on_data=out.append, root=tmp_path)
    assert out == [{"id": 42, "price": 99.25}]
