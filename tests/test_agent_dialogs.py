import json
import shutil
from pathlib import Path

from data_translator import Translator
from data_translator.dialog import run_conversion_dialog, run_intake_dialog
from data_translator.intake_agent import IntakeAgent


def test_two_independent_cli_dialogs_and_intake_decision(tmp_path):
    project = Path(__file__).resolve().parents[1]
    for folder in (".agents", "examples"):
        shutil.copytree(project / folder, tmp_path / folder)
    batch = tmp_path / "inbox/pending/one"
    (batch / "materials").mkdir(parents=True)
    (batch / "需求.md").write_text("整理样例", encoding="utf-8")
    (batch / "materials/source.json").write_text('{"sample": 1}', encoding="utf-8")

    class IntakeModel:
        def propose(self, instructions, context):
            if not context["user_replies"]:
                return {"status": "needs_input", "questions": ["这个是什么样例？"]}
            assert context["user_replies"][-1]["text"] == "研究数据"
            return {
                "status": "candidate",
                "mapping": ["研究数据"],
                "code": json.dumps({"formats": [
                    {"id": "test.research@1", "samples": ["materials/source.json"]}
                ]}),
            }

    class ConversionModel:
        def propose(self, instructions, context):
            if context["user_clarification"]:
                assert "研究数据" not in context["user_clarification"]
                assert "保留邮编" in context["user_clarification"]
                return {"status": "needs_input", "questions": ["数量字段用什么类型？"]}
            return {"status": "needs_input", "questions": ["如何处理邮编？"]}

    intake_agent = IntakeAgent(tmp_path, IntakeModel())
    intake_inputs = iter(["研究数据", "/approve"])
    intake_result = run_intake_dialog(
        intake_agent, "one",
        input_fn=lambda _prompt="": next(intake_inputs),
        output_fn=lambda _line: None,
    )
    assert intake_result["status"] == "published"
    assert intake_result["archived"] is True
    assert "test.research@1" in intake_agent.library.catalog()

    conv_inputs = iter(["保留邮编", "/exit"])
    conv_logs = []
    conv_result = run_conversion_dialog(
        Translator(root=tmp_path, provider=ConversionModel()),
        "demo.person.flat", "demo.person.nested",
        input_fn=lambda _prompt="": next(conv_inputs),
        output_fn=conv_logs.append,
    )
    assert conv_result["status"] == "needs_input"
    assert conv_result["questions"] == ["数量字段用什么类型？"]


def test_duplicate_ends_intake_before_requesting_model(tmp_path):
    project = Path(__file__).resolve().parents[1]
    shutil.copytree(project / "examples", tmp_path / "examples")
    batch = tmp_path / "inbox/pending/repeated"
    (batch / "materials").mkdir(parents=True)
    (batch / "需求.md").write_text("整理样例", encoding="utf-8")
    shutil.copyfile(project / "examples/demo.person.flat/v1/samples/example.json",
                    batch / "materials/again.json")
    result = run_intake_dialog(
        IntakeAgent(tmp_path, object()), "repeated",
        input_fn=lambda _prompt="": "/exit",
        output_fn=lambda _line: None,
    )
    assert result["status"] == "duplicate"
    assert result["matches"][0]["format"] == "demo.person.flat@1"
    assert batch.exists()
