import json
import subprocess

import pytest

from data_translator.errors import ValidationError
from data_translator.providers import CodexProvider


def test_codex_sends_json_payload_and_reads_structured_result(monkeypatch):
    payload = {"status": "needs_input", "questions": ["Supply one paired example"]}
    event = {"type": "item.completed", "item": {
        "type": "agent_message", "text": json.dumps(payload),
    }}
    observed = []

    def run(args, **options):
        observed.append(args)
        if args[1:] == ["login", "status"]:
            return subprocess.CompletedProcess(args, 0)
        assert args[-1] == "-"
        assert "--ephemeral" in args
        assert json.loads(options["input"].split("specified schema.\n", 1)[1]) == {"samples": []}
        return subprocess.CompletedProcess(args, 0, stdout=json.dumps(event), stderr="")

    monkeypatch.setattr("data_translator.providers.subprocess.run", run)
    assert CodexProvider(executable="codex-test").propose("Skill", {"samples": []}) == payload
    assert len(observed) == 2


def test_unauthenticated_codex_stops_before_transmitting_context(monkeypatch):
    def run(args, **options):
        assert args[1:] == ["login", "status"]
        assert "input" not in options
        return subprocess.CompletedProcess(args, 1)

    monkeypatch.setattr("data_translator.providers.subprocess.run", run)
    with pytest.raises(ValidationError, match="codex login"):
        CodexProvider(executable="codex-test").propose("Skill", {"samples": []})


def test_codex_launcher_wires_ppchat_profile_and_source_dirs(tmp_path, monkeypatch):
    from data_translator.codex_launcher import (
        build_codex_command,
        build_conversion_prompt,
        build_intake_prompt,
        should_use_codex_engine,
    )

    monkeypatch.setattr("data_translator.codex_launcher.codex_executable", lambda: "codex-fake.exe")
    source_repo = tmp_path / "external_repo"
    source_repo.mkdir()
    (tmp_path / "references").mkdir()
    (tmp_path / "references/取数项目地址.txt").write_text(f"源项目：{source_repo}\n", encoding="utf-8")
    (tmp_path / "config").mkdir()
    (tmp_path / "config/model.local.toml").write_text(
        '[model]\ndefault_profile = "ppchat"\n\n'
        '[profiles.ppchat]\nprovider = "api"\nbase_url = "https://code.ppchat.vip/v1"\n'
        'model = "gpt-6.3-astra"\napi = "responses"\napi_key = "sk-test-ppchat"\n\n'
        '[profiles.deepseek]\nprovider = "api"\nbase_url = "https://api.deepseek.com/v1"\n'
        'model = "deepseek-chat"\napi = "chat_completions"\napi_key = "sk-test-ds"\n',
        encoding="utf-8",
    )

    assert should_use_codex_engine(tmp_path, profile="ppchat", interactive_tty=True) is True
    assert should_use_codex_engine(tmp_path, profile="deepseek", interactive_tty=True) is False
    assert should_use_codex_engine(tmp_path, profile="ppchat", engine="builtin", interactive_tty=True) is False
    assert should_use_codex_engine(tmp_path, profile="deepseek", engine="codex", interactive_tty=True) is True

    prompt = build_intake_prompt(tmp_path, "batch_a")
    assert "$register-example" in prompt
    assert str(source_repo.resolve()) in prompt

    cmd, env = build_codex_command(tmp_path, prompt=prompt, profile="ppchat")
    assert cmd[0] == "codex-fake.exe"
    assert "--add-dir" in cmd and str(source_repo.resolve()) in cmd
    assert "-m" in cmd and "gpt-6.3-astra" in cmd
    assert any('model_provider="ppchat"' in arg for arg in cmd)
    assert env["DATA_TRANSLATOR_CODEX_API_KEY"] == "sk-test-ppchat"

    conv_prompt = build_conversion_prompt(tmp_path, "a@1", "b@1", auto_publish=True)
    assert "$generate-converter" in conv_prompt
    assert "a@1 → b@1" in conv_prompt

