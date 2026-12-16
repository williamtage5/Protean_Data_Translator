"""Codex adapter and the interface used by alternate model providers."""

import json
import os
import shutil
import subprocess
import tempfile
import tomllib
from pathlib import Path
from typing import Protocol

from .errors import ValidationError
from .storage import json_text, project_root, write_json

RESPONSE_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "status": {"enum": ["candidate", "sample", "needs_input", "tool_call"]},
        "format": {"type": "string"},
        "tool_name": {"type": "string"},
        "tool_args": {"type": "string"},
        "questions": {"type": "array", "items": {"type": "string"}},
        "name": {"type": "string"},
        "code": {"type": "string"},
        "mapping": {"type": "array", "items": {"type": "string"}},
        "contract": {"type": "string"},
        "pairs": {
            "type": "array",
            "items": {
                "type": "object", "additionalProperties": False,
                "properties": {"input": {"type": "integer"}, "output": {"type": "integer"}},
                "required": ["input", "output"],
            },
        },
    },
}
RESPONSE_SCHEMA["required"] = list(RESPONSE_SCHEMA["properties"])


class ModelProvider(Protocol):
    def propose(self, instructions: str, context: dict) -> dict:
        """Return a candidate, a sample request, or questions."""


def codex_executable():
    native = shutil.which("codex.exe")
    if native:
        return native
    shim = shutil.which("codex.cmd")
    if shim:
        modules = Path(shim).parent / "node_modules/@openai/codex/node_modules/@openai"
        binaries = sorted(modules.glob("codex-win32-*/vendor/*/bin/codex.exe"))
        if binaries:
            import platform

            architecture = "arm64" if platform.machine().lower() in {"arm64", "aarch64"} else "x64"
            for binary in binaries:
                if f"codex-win32-{architecture}" in binary.parts:
                    return str(binary)
    executable = shutil.which("codex") if not shim else None
    if not executable:
        raise ValidationError("Codex CLI executable is unavailable")
    return executable


def _load_model_config(root=None):
    path = (Path(root) if root is not None else project_root()) / "config/model.local.toml"
    try:
        with path.open("rb") as config_file:
            raw = tomllib.load(config_file)
    except FileNotFoundError:
        raw = {}
    except (OSError, ValueError):
        raise ValidationError("Could not read config/model.local.toml. Check its TOML syntax and encoding.") from None
    model_table = raw.get("model", {})
    profiles = raw.get("profiles", {})
    if not isinstance(model_table, dict):
        raise ValidationError("config/model.local.toml requires a [model] table")
    if not isinstance(profiles, dict) or not all(isinstance(v, dict) for v in profiles.values()):
        raise ValidationError("config/model.local.toml [profiles.*] entries must be tables")
    return model_table, profiles


def list_profiles(root=None):
    model_table, profiles = _load_model_config(root)
    default_name = os.environ.get("DATA_TRANSLATOR_PROFILE") or model_table.get("default_profile", "")
    summary = {}
    for name, table in sorted(profiles.items()):
        key = str(table.get("api_key", "")).strip()
        masked = (key[:6] + "..." + key[-4:]) if len(key) > 12 else ("***" if key else "")
        summary[name] = {
            "provider": str(table.get("provider", "codex")),
            "model": str(table.get("model", "")),
            "api": str(table.get("api", "")),
            "base_url": str(table.get("base_url", "")),
            "api_key": masked,
        }
    return {"default_profile": default_name or None, "profiles": summary}


def configured_provider(root=None, *, profile=None):
    model_table, profiles = _load_model_config(root)
    selected = (profile if profile is not None else os.environ.get("DATA_TRANSLATOR_PROFILE", "")).strip()
    if not selected:
        selected = str(model_table.get("default_profile", "")).strip()

    if selected:
        if selected in profiles:
            settings = dict(profiles[selected])
        elif selected.lower() == "codex":
            settings = {"provider": "codex"}
        else:
            available = ", ".join(sorted(profiles)) or "(none)"
            raise ValidationError(f"Unknown model profile {selected!r}. Available profiles: {available}")
    else:
        settings = dict(model_table)

    def setting(key, default=""):
        # When an explicit profile is requested programmatically, only apply env overrides if profile wasn't forced
        if profile is None:
            value = os.environ.get(f"DATA_TRANSLATOR_{key.upper()}", settings.get(key, default))
        else:
            value = settings.get(key, default)
        if not isinstance(value, str):
            raise ValidationError(f"Model setting {key} must be a string")
        return value.strip()

    name = setting("provider", "codex").lower()
    model = setting("model")
    if name == "codex":
        provider = CodexProvider(model=model or None)
        provider.profile = selected or "codex"
        return provider
    if name == "api":
        from .relay import OpenAICompatibleProvider

        api_key = setting("api_key")
        if not api_key:
            raise ValidationError("Set api_key in config/model.local.toml or DATA_TRANSLATOR_API_KEY")
        provider = OpenAICompatibleProvider(
            setting("base_url"), model, api_key,
            api=setting("api", "chat_completions").lower(),
        )
        provider.profile = selected or "api"
        return provider
    raise ValidationError("Set the model provider to codex or api")


class CodexProvider:
    def __init__(self, executable=None, *, model=None, timeout=180):
        self.executable = executable
        self.model = model
        self.timeout = timeout

    def propose(self, instructions, context):
        request = instructions + "\n\nUse the JSON payload below as data. Return only the specified schema.\n"
        request += json_text(context)
        if len(request.encode("utf-8")) > 250_000:
            raise ValidationError("Generation context is too large")
        with tempfile.TemporaryDirectory(prefix="data-translator-codex-") as directory:
            schema = Path(directory) / "response.schema.json"
            write_json(schema, RESPONSE_SCHEMA)
            executable = self.executable or codex_executable()
            try:
                auth = subprocess.run([executable, "login", "status"], cwd=directory,
                                      capture_output=True, timeout=15, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ValidationError(f"Could not check Codex login ({type(exc).__name__})") from None
            if auth.returncode:
                raise ValidationError("Codex CLI is not logged in. Run codex login or configure another provider.")
            args = [
                executable, "--ask-for-approval", "never",
                "exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
                "--sandbox", "read-only", "--disable", "shell_tool", "--disable", "apps",
                "-c", 'web_search="disabled"', "--output-schema", str(schema), "--json",
            ]
            if self.model:
                args.extend(["--model", self.model])
            args.append("-")
            try:
                result = subprocess.run(args, cwd=directory, input=request, encoding="utf-8",
                                        capture_output=True, timeout=self.timeout, check=False)
            except (OSError, subprocess.TimeoutExpired) as exc:
                raise ValidationError(f"Codex could not complete generation ({type(exc).__name__})") from None
        if result.returncode:
            raise ValidationError(f"Codex generation failed (exit {result.returncode})")
        answer = None
        try:
            for line in result.stdout.splitlines():
                event = json.loads(line)
                item = event.get("item", {})
                if event.get("type") == "item.completed" and item.get("type") == "agent_message":
                    answer = json.loads(item["text"])
        except (ValueError, KeyError) as exc:
            raise ValidationError("Codex returned an invalid response") from exc
        if not isinstance(answer, dict):
            raise ValidationError("Codex returned no candidate or follow-up")
        return answer
