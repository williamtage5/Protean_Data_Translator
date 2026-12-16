import io
import json
from types import SimpleNamespace

import pytest

from data_translator.errors import ValidationError
from data_translator.providers import configured_provider
from data_translator.relay import OpenAICompatibleProvider
from data_translator import Translator


@pytest.mark.parametrize("api,endpoint", [
    ("chat_completions", "chat/completions"),
    ("responses", "responses"),
])
def test_relay_request_and_response(api, endpoint, monkeypatch):
    for key, value in {
        "PROVIDER": "api", "BASE_URL": "https://relay.example/v1/",
        "MODEL": "test-model", "API_KEY": "synthetic-key", "API": api,
    }.items():
        monkeypatch.setenv(f"DATA_TRANSLATOR_{key}", value)
    provider = configured_provider()
    answer = {"status": "needs_input", "questions": ["Supply a paired record"]}
    output = json.dumps(answer)
    response = (
        {"choices": [{"message": {"content": output}}]} if api == "chat_completions"
        else {"output": [{"type": "message", "content": [{"type": "output_text", "text": output}]}]}
    )

    def open_request(request, *, timeout):
        assert request.full_url == f"https://relay.example/v1/{endpoint}"
        assert request.get_header("Authorization") == "Bearer synthetic-key"
        payload = json.loads(request.data)
        assert payload["model"] == "test-model"
        messages = payload["messages"] if api == "chat_completions" else payload["input"]
        assert json.loads(messages[1]["content"]) == {"samples": []}
        return io.BytesIO(json.dumps(response).encode())

    provider._opener = SimpleNamespace(open=open_request)
    assert provider.propose("Generate a converter", {"samples": []}) == answer


def test_relay_uses_project_config_and_environment_overrides(tmp_path, monkeypatch):
    config = tmp_path / "config" / "model.local.toml"
    config.parent.mkdir()
    config.write_text(
        '[model]\nprovider = "api"\nbase_url = "https://relay.example/v1"\n'
        'model = "file-model"\napi = "responses"\napi_key = "test-file-key"\n',
        encoding="utf-8",
    )
    for field in ("PROVIDER", "BASE_URL", "MODEL", "API_KEY", "API"):
        monkeypatch.delenv(f"DATA_TRANSLATOR_{field}", raising=False)
    provider = configured_provider(tmp_path)
    assert provider.model == "file-model"
    assert provider.url == "https://relay.example/v1/responses"
    assert provider._api_key == "test-file-key"
    monkeypatch.setenv("DATA_TRANSLATOR_API_KEY", "test-environment-key")
    assert configured_provider(tmp_path)._api_key == "test-environment-key"


def test_known_converter_does_not_need_api_credentials(monkeypatch):
    monkeypatch.setenv("DATA_TRANSLATOR_PROVIDER", "api")
    monkeypatch.delenv("DATA_TRANSLATOR_API_KEY", raising=False)
    outputs = []
    Translator().translate("demo.person.flat", "demo.person.nested",
                           {"person_id": "42", "name": "Lin", "postal_code": "00123"},
                           on_data=outputs.append)
    assert outputs[0]["id"] == 42


def test_api_rejects_nonlocal_cleartext():
    with pytest.raises(ValidationError, match="HTTPS"):
        OpenAICompatibleProvider("http://relay.example/v1", "test-model", "synthetic-key")


def test_named_profiles_switch_between_ppchat_deepseek_and_codex(tmp_path, monkeypatch):
    from data_translator.providers import CodexProvider, list_profiles

    config = tmp_path / "config" / "model.local.toml"
    config.parent.mkdir()
    config.write_text(
        '[model]\ndefault_profile = "ppchat"\n\n'
        '[profiles.ppchat]\nprovider = "api"\nbase_url = "https://code.ppchat.vip/v1"\n'
        'model = "gpt-6.3-astra"\napi = "responses"\napi_key = "sk-ppchat-test-123456"\n\n'
        '[profiles.deepseek]\nprovider = "api"\nbase_url = "https://api.deepseek.com/v1"\n'
        'model = "deepseek-chat"\napi = "chat_completions"\napi_key = "sk-deepseek-test-654321"\n\n'
        '[profiles.codex]\nprovider = "codex"\nmodel = ""\n',
        encoding="utf-8",
    )
    for field in ("PROFILE", "PROVIDER", "BASE_URL", "MODEL", "API_KEY", "API"):
        monkeypatch.delenv(f"DATA_TRANSLATOR_{field}", raising=False)

    # Default profile -> ppchat
    p_default = configured_provider(tmp_path)
    assert isinstance(p_default, OpenAICompatibleProvider)
    assert p_default.model == "gpt-6.3-astra"
    assert p_default.api == "responses"

    # Explicit profile -> deepseek
    p_ds = configured_provider(tmp_path, profile="deepseek")
    assert isinstance(p_ds, OpenAICompatibleProvider)
    assert p_ds.model == "deepseek-chat"
    assert p_ds.api == "chat_completions"

    # Explicit profile -> codex
    p_codex = configured_provider(tmp_path, profile="codex")
    assert isinstance(p_codex, CodexProvider)

    # Env var DATA_TRANSLATOR_PROFILE switches default
    monkeypatch.setenv("DATA_TRANSLATOR_PROFILE", "deepseek")
    assert configured_provider(tmp_path).model == "deepseek-chat"

    # Unknown profile raises clear error
    with pytest.raises(ValidationError, match="Unknown model profile"):
        configured_provider(tmp_path, profile="nonexistent")

    # list_profiles masks API keys
    summary = list_profiles(tmp_path)
    assert summary["profiles"]["ppchat"]["api_key"].startswith("sk-ppc")
    assert "test-123" not in summary["profiles"]["ppchat"]["api_key"]

