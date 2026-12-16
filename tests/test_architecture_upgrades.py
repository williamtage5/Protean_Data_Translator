import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from data_translator import Translator
from data_translator.dialog import run_conversion_dialog, run_intake_dialog
from data_translator.errors import ConverterNotFoundError, ValidationError
from data_translator.intake_agent import IntakeAgent
from data_translator.runtime import translate
from data_translator.schema import compare_schemas, infer_schema
from data_translator.storage import write_json
from data_translator.validation import check_candidate


def _copy_agents(tmp_path):
    project = Path(__file__).resolve().parents[1]
    shutil.copytree(project / ".agents", tmp_path / ".agents")


def test_schema_inference_and_three_tier_similarity(tmp_path):
    _copy_agents(tmp_path)
    # Seed an existing format with explicit schema
    b1 = tmp_path / "inbox/pending/initial"
    (b1 / "materials").mkdir(parents=True)
    (b1 / "需求.md").write_text("初始登记行情格式", encoding="utf-8")
    write_json(b1 / "materials/q1.json", {
        "bond_code": "240011.IB", "trade_date": "2026-12-15", "yield_pct": 2.15, "vol": 500
    })
    agent = IntakeAgent(tmp_path)
    plan = {"require_fetch": False, "formats": [{"id": "mkt.quote@1", "samples": ["materials/q1.json"]}]}
    res = agent.library.publish_batch("initial", plan)
    assert res["status"] == "published"
    entry = agent.library.catalog()["mkt.quote@1"]
    assert entry["schema"].endswith("schema.json")
    assert set(entry["fields"]) == {"bond_code", "trade_date", "yield_pct", "vol"}

    # Tier 2: Same structure, completely different values (hash check misses it, schema catches it!)
    b2 = tmp_path / "inbox/pending/same_struct_new_day"
    (b2 / "materials").mkdir(parents=True)
    (b2 / "需求.md").write_text("第二天行情样例", encoding="utf-8")
    write_json(b2 / "materials/q2.json", {
        "bond_code": "250001.IB", "trade_date": "2026-12-16", "yield_pct": 1.98, "vol": 800
    })
    assert agent.library.check_batch("same_struct_new_day") == []
    similar = agent.library.find_similar("same_struct_new_day")
    assert len(similar) == 1
    assert similar[0]["format"] == "mkt.quote@1"
    assert similar[0]["match"] == "exact_structure"
    assert similar[0]["similarity"] == 1.0

    # IntakeAgent stops and asks user BEFORE calling the model
    analysis = IntakeAgent(tmp_path, provider=object()).analyze("same_struct_new_day")
    assert analysis["status"] == "needs_input"
    assert analysis["similar_formats"][0]["match"] == "exact_structure"
    assert "字段结构完全一致" in analysis["questions"][0]

    # Tier 3: High structural similarity (3 of 5 union fields -> 0.6 Jaccard) with added/missing fields
    b3 = tmp_path / "inbox/pending/evolved_struct"
    (b3 / "materials").mkdir(parents=True)
    (b3 / "需求.md").write_text("新增字段样例", encoding="utf-8")
    write_json(b3 / "materials/q3.json", {
        "bond_code": "250002.IB", "trade_date": "2026-12-16", "yield_pct": "2.01", "source": "CFETS"
    })
    sim3 = agent.library.find_similar("evolved_struct")
    assert len(sim3) == 1
    assert sim3[0]["match"] == "similar_structure"
    assert sim3[0]["added_fields"] == ["source"]
    assert sim3[0]["missing_fields"] == ["vol"]
    assert "yield_pct" in sim3[0]["type_diffs"]


def test_intake_pair_handoff_to_conversion_and_aligned_sample(tmp_path):
    _copy_agents(tmp_path)
    src_fetch = (
        "def fetch_data(trade_date='2026-12-15', limit=2):\n"
        "    return [{'code': '240011', 'dt': trade_date, 'side': 'B', 'px': 100.5}][:limit]\n"
    )
    dst_fetch = (
        "def fetch_data(trade_date='2026-12-15', limit=2):\n"
        "    return [{'symbol': '240011', 'date': trade_date, 'direction': 'BUY', 'price': 100.5}][:limit]\n"
    )
    batch = tmp_path / "inbox/pending/first_pair"
    (batch / "materials").mkdir(parents=True)
    (batch / "需求.md").write_text("首次提交输入输出样例和取数", encoding="utf-8")
    write_json(batch / "materials/in.json", {"code": "240011", "dt": "2026-12-15", "side": "B", "px": 100.5})
    write_json(batch / "materials/out.json", {"symbol": "240011", "date": "2026-12-15", "direction": "BUY", "price": 100.5})

    converter_code = (
        "SIDE_MAP = {'B': 'BUY', 'S': 'SELL'}\n\n"
        "def convert(record):\n"
        "    return {\n"
        "        'symbol': record['code'],\n"
        "        'date': record['dt'],\n"
        "        'direction': SIDE_MAP[record['side']],\n"
        "        'price': float(record['px']),\n"
        "    }\n"
    )

    class CombinedProvider:
        def propose(self, instructions, context):
            if "batch" in context:
                return {
                    "status": "candidate",
                    "mapping": ["登记输入输出对"],
                    "code": json.dumps({
                        "require_fetch": True,
                        "conversion_pair": {"source": "src.trade@1", "target": "dst.trade@1", "rule": "default"},
                        "formats": [
                            {
                                "id": "src.trade@1",
                                "samples": ["materials/in.json"],
                                "fetch": {"code": src_fetch, "function": "fetch_data", "parameters": {"limit": 1}},
                            },
                            {
                                "id": "dst.trade@1",
                                "samples": ["materials/out.json"],
                                "fetch": {"code": dst_fetch, "function": "fetch_data", "parameters": {"limit": 1}},
                            },
                        ],
                    }),
                }
            # Conversion phase: verify explicit schemas are supplied to the model
            assert "code" in context["input_schema"]["fields"]
            assert "symbol" in context["output_schema"]["fields"]
            if not context["paired_examples"]:
                return {"status": "needs_input", "questions": ["请使用 /sample 拉取对齐样本或提供配对样例。"]}
            return {
                "status": "candidate",
                "name": "trade_side_map",
                "mapping": ["side -> direction via SIDE_MAP"],
                "contract": "Maps trade record with top-level SIDE_MAP constant",
                "code": converter_code,
                "pairs": [],
            }

    # Drive Intake -> Handoff -> Conversion with /sample aligned fetch -> Approve in one continuous flow!
    inputs = iter([
        "/approve", "y",                                        # approve intake + verify fetch
        "y",                                                    # handoff directly to conversion Agent
        '/sample {"trade_date": "2026-12-16", "limit": 1}',     # pull aligned live samples from both fetch.py
        "y",                                                    # pair aligned samples as evidence
        "/approve tester",                                      # approve converter
    ])
    logs = []
    result = run_intake_dialog(
        IntakeAgent(tmp_path, CombinedProvider()),
        "first_pair",
        handoff=True,
        input_fn=lambda _p="": next(inputs),
        output_fn=logs.append,
    )
    assert result["status"] == "published"

    # Strict mode & runtime translate work cleanly
    out = []
    translate("src.trade@1", "dst.trade@1", {"code": "250001", "dt": "2026-12-16", "side": "S", "px": 99.8},
              on_data=out.append, root=tmp_path)
    assert out == [{"symbol": "250001", "date": "2026-12-16", "direction": "SELL", "price": 99.8}]

    # CLI schemas & pairs commands return structured inventory
    pairs_out = subprocess.check_output(
        [sys.executable, "-m", "data_translator", "--root", str(tmp_path), "pairs"],
        text=True, encoding="utf-8",
    )
    pairs_data = json.loads(pairs_out)
    assert pairs_data["formats"]["src.trade@1"]["has_verified_fetch"] is True
    assert "src.trade@1>dst.trade@1#default" in pairs_data["converters"]


def test_strict_mode_blocks_ai_generation(tmp_path):
    _copy_agents(tmp_path)
    translator = Translator(root=tmp_path, provider=object())
    with pytest.raises(ConverterNotFoundError):
        translator.translate("no.such.in@1", "no.such.out@1", {"a": 1}, on_data=lambda _x: None, mode="strict")


def test_literal_constants_and_one_to_many_filtering(tmp_path):
    _copy_agents(tmp_path)
    # Non-literal top-level assignment must still be rejected
    with pytest.raises(ValidationError, match="literal"):
        check_candidate({
            "name": "bad_const",
            "mapping": ["x"],
            "contract": "x",
            "code": "BAD = open('x')\ndef convert(record):\n    return record\n",
        })

    # Literal top-level constant + 1-to-N list output + None filtering works end-to-end
    write_json(tmp_path / "examples/in.json", {"id": "1", "legs": [10, 20], "active": True})
    write_json(tmp_path / "examples/out.json", {"id": "1", "leg": 100})
    write_json(tmp_path / "examples/catalog.json", {
        "demo.multi.in@1": {"samples": ["in.json"]},
        "demo.multi.out@1": {"samples": ["out.json"]},
    })
    code = (
        "SCALE = 10\n\n"
        "def convert(record):\n"
        "    if not record.get('active'):\n"
        "        return None\n"
        "    return [{'id': record['id'], 'leg': v * SCALE} for v in record['legs']]\n"
    )
    evidence = [
        {"input": {"id": "1", "legs": [10, 20], "active": True},
         "output": [{"id": "1", "leg": 100}, {"id": "1", "leg": 200}]},
        {"input": {"id": "2", "legs": [5], "active": False},
         "output": None},
    ]

    class Provider:
        def propose(self, *_):
            return {
                "status": "candidate",
                "name": "split_legs",
                "mapping": ["legs -> multiple rows scaled by SCALE, inactive -> None"],
                "contract": "1-to-N split with filtering",
                "code": code,
                "pairs": [],
            }

    translator = Translator(root=tmp_path, provider=Provider())
    task = translator.generate("demo.multi.in@1", "demo.multi.out@1", evidence=evidence)
    assert task["status"] == "pending_approval"
    translator.approve(task["id"], approved_by="tester", evidence=evidence, reviewed_code=task["code"])

    emitted = []
    count = translate(
        "demo.multi.in@1", "demo.multi.out@1",
        [
            {"id": "A", "legs": [1, 2, 3], "active": True},
            {"id": "B", "legs": [9], "active": False},
        ],
        on_data=emitted.append,
        root=tmp_path,
    )
    assert count == 3
    assert emitted == [{"id": "A", "leg": 10}, {"id": "A", "leg": 20}, {"id": "A", "leg": 30}]


def test_new_batch_split_input_output_dirs_and_auto_pairs_handoff(tmp_path):
    _copy_agents(tmp_path)
    project = Path(__file__).resolve().parents[1]
    shutil.copytree(project / "inbox/_template", tmp_path / "inbox/_template")

    created = json.loads(subprocess.check_output(
        [sys.executable, "-m", "data_translator", "--root", str(tmp_path), "new-batch", "split_pair_demo"],
        text=True, encoding="utf-8",
    ))
    batch_dir = Path(created["path"])
    assert (batch_dir / "input").is_dir()
    assert (batch_dir / "output").is_dir()
    assert (batch_dir / "需求.md").is_file()

    write_json(batch_dir / "input/sample.json", {"k": "10", "tag": "A"})
    write_json(batch_dir / "output/sample.json", {"key": 10, "label": "A"})
    write_json(batch_dir / "pairs.json", [
        {"input": {"k": "10", "tag": "A"}, "output": {"key": 10, "label": "A"}},
    ])

    class Provider:
        def propose(self, instructions, context):
            if "batch" in context:
                assert "input/sample.json" in context["input_files"]
                assert "output/sample.json" in context["output_files"]
                assert len(context["paired_examples"]) == 1
                return {
                    "status": "candidate",
                    "mapping": ["分目录登记输入与输出格式"],
                    "code": json.dumps({
                        "require_fetch": False,
                        "conversion_pair": {"source": "split.in@1", "target": "split.out@1", "rule": "default"},
                        "formats": [
                            {"id": "split.in@1", "samples": ["input/sample.json"]},
                            {"id": "split.out@1", "samples": ["output/sample.json"]},
                        ],
                    }),
                }
            # Conversion Agent should automatically receive pairs.json from the handoff!
            assert len(context["paired_examples"]) == 1
            return {
                "status": "candidate",
                "name": "split_in_to_out",
                "mapping": ["k -> int key, tag -> label"],
                "contract": "Converts split.in@1 to split.out@1",
                "code": "def convert(record):\n    return {'key': int(record['k']), 'label': record['tag']}\n",
                "pairs": [],
            }

    inputs = iter(["/approve", "y", "/approve tester"])
    result = run_intake_dialog(
        IntakeAgent(tmp_path, Provider()),
        "split_pair_demo",
        handoff=True,
        input_fn=lambda _p="": next(inputs),
        output_fn=lambda _line: None,
    )
    assert result["status"] == "published"
    out = []
    translate("split.in@1", "split.out@1", {"k": "99", "tag": "Z"}, on_data=out.append, root=tmp_path)
    assert out == [{"key": 99, "label": "Z"}]


def test_pair_batch_naming_convention_with_2_separator(tmp_path):
    from data_translator.ingestion import parse_batch_pair

    assert parse_batch_pair("ddb.cffex.depth_2_rates.cffex.depth") == {
        "source": "ddb.cffex.depth@1", "target": "rates.cffex.depth@1", "rule": "default",
    }
    assert parse_batch_pair("ddb.cffex.depth@2_2_rates.cffex.depth@1") == {
        "source": "ddb.cffex.depth@2", "target": "rates.cffex.depth@1", "rule": "default",
    }

    project = Path(__file__).resolve().parents[1]
    shutil.copytree(project / "inbox/_template", tmp_path / "inbox/_template")
    created = json.loads(subprocess.check_output(
        [sys.executable, "-m", "data_translator", "--root", str(tmp_path),
         "new-batch", "ddb.cffex.depth@1", "rates.cffex.depth@1"],
        text=True, encoding="utf-8",
    ))
    assert created["batch"] == "ddb.cffex.depth_2_rates.cffex.depth"
    assert created["conversion_pair"] == {
        "source": "ddb.cffex.depth@1", "target": "rates.cffex.depth@1", "rule": "default",
    }
    note = Path(created["requirements"]).read_text(encoding="utf-8")
    assert "`ddb.cffex.depth@1` → `rates.cffex.depth@1`" in note


def test_direct_pending_root_publishes_archives_and_resets_clean(tmp_path):
    from data_translator.ingestion import ExampleLibrary

    project = Path(__file__).resolve().parents[1]
    shutil.copytree(project / "inbox/_template", tmp_path / "inbox/_template")
    pending = tmp_path / "inbox/pending"
    (pending / "input").mkdir(parents=True)
    (pending / "output").mkdir(parents=True)
    (pending / "需求.md").write_text("直接投放测试", encoding="utf-8")
    write_json(pending / "input/in.json", {"a": 1})
    write_json(pending / "output/out.json", {"b": 2})

    lib = ExampleLibrary(tmp_path)
    assert lib.check_batch("pending") == []
    res = lib.publish_batch("pending", {
        "require_fetch": False,
        "conversion_pair": {"source": "direct.in@1", "target": "direct.out@1", "rule": "default"},
        "formats": [
            {"id": "direct.in@1", "samples": ["input/in.json"]},
            {"id": "direct.out@1", "samples": ["output/out.json"]},
        ],
    })
    assert res["status"] == "published"
    assert res["archived"] is True
    assert res["archive_name"] == "direct.in_2_direct.out"
    assert (tmp_path / "inbox/processed/direct.in_2_direct.out/input/in.json").is_file()
    assert (tmp_path / "inbox/processed/direct.in_2_direct.out/output/out.json").is_file()
    # Clean reset in inbox/pending/ for next task
    assert (pending / "input").is_dir() and list((pending / "input").iterdir()) == []
    assert (pending / "output").is_dir() and list((pending / "output").iterdir()) == []
    assert (pending / "需求.md").is_file()



