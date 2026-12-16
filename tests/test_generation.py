import os
import shutil
import importlib
from pathlib import Path

import pytest

from data_translator import Translator
from data_translator.errors import ConverterNotFoundError, ValidationError
from data_translator.registry import Pair, Registry
from data_translator.runtime import get_converter
from data_translator.storage import write_json
from data_translator.validation import SubprocessTrialRunner

INPUT = "test.input@1"
OUTPUT = "test.output@1"
CODE = "def convert(record):\n    return {'id': int(record['key'])}\n"
EVIDENCE = [{"input": {"key": "7"}, "output": {"id": 7}}]


class Model:
    def __init__(self, *answers):
        self.answers = iter(answers)
        self.calls = 0

    def propose(self, instructions, context):
        assert "generate-converter" in instructions
        self.calls += 1
        self.context = context
        return next(self.answers)


class Trial:
    def run(self, code, records):
        # The test-generated candidate is a known source string.
        assert code == CODE
        return [{"id": int(row["key"])} for row in records]


def answer():
    return {"status": "candidate", "name": "key_to_id", "code": CODE,
            "mapping": ["key -> id"], "contract": "Numeric key -> integer id",
            "pairs": [{"input": 0, "output": 0}]}


@pytest.fixture
def project(tmp_path):
    skills = Path(__file__).absolute().parents[1] / ".agents"
    shutil.copytree(skills, tmp_path / ".agents")
    write_json(tmp_path / "examples" / "input.json", {"key": "5"})
    write_json(tmp_path / "examples" / "output.json", {"id": 5})
    write_json(tmp_path / "examples" / "catalog.json", {
        INPUT: {"samples": ["input.json"]},
        OUTPUT: {"samples": ["output.json"]},
    })
    return tmp_path


def test_unknown_noninteractive_approves_and_reuses_after_restart(project, monkeypatch):
    provider = Model(answer())
    translator = Translator(root=project, provider=provider, trial_runner=Trial())
    outputs = []
    task = translator.translate(INPUT, OUTPUT, {"key": "987654321"}, on_data=outputs.append,
                                interactive=False)
    assert task["status"] == "pending_approval"
    assert outputs == []
    assert "987654321" not in str(provider.context)
    assert "987654321" not in translator._task_path(task["id"]).read_text(encoding="utf-8")
    assert translator.generate(INPUT, OUTPUT)["id"] == task["id"]
    assert provider.calls == 1
    with pytest.raises(ConverterNotFoundError):
        get_converter(INPUT, OUTPUT, root=project)
    restarted = Translator(root=project, provider=Model(), trial_runner=Trial())
    assert restarted.preview(task["id"])[0] == {"input": {"key": "5"}, "output": {"id": 5}}
    restarted.approve(task["id"], approved_by="tester")
    assert restarted.translate(INPUT, OUTPUT, {"key": "9"}, on_data=outputs.append) == 1
    assert outputs == [{"id": 9}]
    assert (project / "converters/key_to_id/versions/v1/converter.py").exists()
    assert restarted.verify(INPUT, OUTPUT)["tests_passed"] == 1


def test_interactive_flow_keeps_explicit_evidence_out_of_task(project):
    translator = Translator(root=project, provider=Model(answer()), trial_runner=Trial())
    outputs = []

    def reviewer(task, trials):
        assert trials[0] == EVIDENCE[0]
        assert "paired_examples" not in task
        return True

    assert translator.translate(INPUT, OUTPUT, {"key": "33"}, on_data=outputs.append,
                                reviewer=reviewer, evidence=EVIDENCE) == 1
    assert outputs == [{"id": 33}]


def test_verified_sampling_can_request_clarification(project, monkeypatch):
    model = Model({"status": "sample", "format": INPUT},
                  {"status": "needs_input", "questions": ["Supply a matching target record"]})
    translator = Translator(root=project, provider=model, trial_runner=Trial())

    def stub_fetch(format_id, limit):
        assert (format_id, limit) == (INPUT, 5)
        return [{"key": "sample_should_stay_in_memory"}]

    monkeypatch.setattr(translator.examples, "sample_live", stub_fetch)
    task = translator.generate(INPUT, OUTPUT)
    assert task["status"] == "needs_input"
    assert model.context["live_samples"][0]["records"] == [{"key": "sample_should_stay_in_memory"}]
    assert "sample_should_stay_in_memory" not in translator._task_path(task["id"]).read_text()
    assert not Registry(project).catalog()


def test_update_and_activate_existing_version(project):
    translator = Translator(root=project, provider=Model(answer(), answer()), trial_runner=Trial())
    first = translator.generate(INPUT, OUTPUT)
    assert translator.approve(first["id"], approved_by="tester")["active"] == 1
    second = translator.generate(INPUT, OUTPUT, update=True)
    assert translator.approve(second["id"], approved_by="tester")["active"] == 2
    registry = Registry(project)
    registry.activate(Pair(INPUT, OUTPUT), 1)
    assert registry.lookup(Pair(INPUT, OUTPUT))["active"] == 1


def test_failure_never_publishes(project):
    class WrongTrial:
        def run(self, code, records):
            return [{"id": 999}]

    translator = Translator(root=project, provider=Model(answer(), answer()), trial_runner=WrongTrial())
    with pytest.raises(ValidationError, match="differs"):
        translator.generate(INPUT, OUTPUT)
    assert not Registry(project).catalog()


def test_subprocess_executes_candidate():
    assert SubprocessTrialRunner().run(CODE, [{"key": "10"}]) == [{"id": 10}]
