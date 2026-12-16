"""Launch native Codex CLI sessions pre-wired with project Skills, source dirs, and model profile."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from .agent_tools import parse_reference_dirs
from .ingestion import parse_batch_pair
from .providers import _load_model_config, codex_executable
from .storage import project_root


def resolve_profile_config(root=None, *, profile=None) -> tuple[str, dict]:
    """Return (profile_name, settings_dict) from config/model.local.toml."""
    model_table, profiles = _load_model_config(root)
    selected = (profile if profile is not None else os.environ.get("DATA_TRANSLATOR_PROFILE", "")).strip()
    if not selected:
        selected = str(model_table.get("default_profile", "")).strip()
    if selected and selected in profiles:
        return selected, dict(profiles[selected])
    if selected and selected.lower() == "codex":
        return "codex", {"provider": "codex"}
    if selected:
        return selected, dict(model_table)
    return str(model_table.get("provider", "codex")), dict(model_table)


def should_use_codex_engine(root=None, *, profile=None, engine="auto", interactive_tty=None) -> bool:
    """Decide whether to launch native Codex CLI or the built-in Python dialog."""
    if engine == "codex":
        return True
    if engine == "builtin":
        return False
    # Auto mode: prefer native Codex CLI when interactive (or spawning windows) and profile is compatible
    is_tty = sys.stdin.isatty() and sys.stdout.isatty() if interactive_tty is None else interactive_tty
    if not is_tty:
        return False
    _name, settings = resolve_profile_config(root, profile=profile)
    provider = str(settings.get("provider", "codex")).strip().lower()
    api_kind = str(settings.get("api", "responses")).strip().lower()
    # Native Codex CLI works seamlessly with codex auth or responses-compatible relays (e.g. ppchat)
    if provider == "api" and api_kind == "chat_completions":
        return False
    try:
        codex_executable()
        return True
    except Exception:
        return False


def build_intake_prompt(root: Path, batch=None, *, references=()) -> str:
    source_dirs = parse_reference_dirs(root)
    lines = [
        "请使用本项目的 $register-example Skill 完成资料整理与入库。",
        f"项目根目录: {root}",
    ]
    if batch == "pending":
        lines.append(
            "目标批次: inbox/pending/（直接投放区，批次标识为 `pending`；请直接阅读 inbox/pending/需求.md，"
            "并检查 inbox/pending/input/、inbox/pending/output/、pairs.json；输入/输出格式 ID 唯一以 需求.md 为准）。"
        )
    elif batch:
        lines.append(f"目标批次: inbox/pending/{batch}/（目录名无须拘泥，输入/输出格式 ID 唯一以其中的 需求.md 为准；请检查 input/、output/、pairs.json 或 materials/）。")
    else:
        lines.append("请先列出 inbox/pending/ 下的待整理批次并向我确认要处理的批次。")
    if references:
        lines.append("显式指定的参考文件: " + ", ".join(references))
    if source_dirs:
        lines.append("授权可访问的源项目目录（可直接读取代码并在该目录下实测取数）: " + ", ".join(str(d) for d in source_dirs))
    lines.extend([
        "执行要求:",
        "1. 第一时间运行 `python -m data_translator check-batch <批次>` 检查重复与 Schema 结构相似性。",
        "2. 【强制前置提示】只要 `check-batch` 返回 `duplicate`、`needs_review`，或 `similar_formats` 非空（哪怕只有 input 或 output 单边命中了格式库中已有格式），必须立即暂停整理并第一时间直接向用户汇报：具体是哪一侧（input 还是 output）的哪个文件命中了已有格式 ID、匹配类型（完全重复 / 记录重合 / 结构一致或高度相似）及字段差异，并直接询问用户是要：(a) 直接复用已有格式（不再重复登记该侧，仅登记另一侧新格式并在转换对中引用已有格式）、(b) 补充已有格式（supplement_existing），还是 (c) 确认仍按新格式独立登记。未获用户确认前不要继续整理或发布。",
        "3. 如涉及取数脚本或源项目取数，可到对应源项目目录探索并尝试运行取数，全面理解真实数据形态。",
        "4. 将整理好的方案写入 `_prepared/plan.json`（含 input/output 两个格式时请填写 `conversion_pair`），向我展示方案和取数代码待确认。",
        "5. 我确认后再执行 `python -m data_translator publish-batch <批次>`（含取数验证时加 `--verify-fetch`）。",
    ])
    return "\n".join(lines)


def build_conversion_prompt(root: Path, source=None, target=None, *, rule="default",
                            references=(), evidence_file=None, update=False, auto_publish=False) -> str:
    source_dirs = parse_reference_dirs(root)
    lines = [
        "请使用本项目的 $generate-converter Skill 完成数据转换器开发、测试与发布。",
        f"项目根目录: {root}",
    ]
    if source and target:
        lines.append(f"目标转换对: {source} → {target} (rule={rule}, update={update})")
    else:
        lines.append("请先运行 `python -m data_translator pairs` 查看已登记格式与现有转换器，并向我确认输入/输出格式。")
    if evidence_file:
        lines.append(f"配对验证样例文件: {evidence_file}")
    if references:
        lines.append("显式指定的参考文件: " + ", ".join(references))
    if source_dirs:
        lines.append("授权可访问的源项目目录（可查看源/目标定义与取数逻辑）: " + ", ".join(str(d) for d in source_dirs))
    lines.extend([
        "请严格按照以下三步交互确认流程推进（每一步完成后必须暂停等待我确认，切勿跳步直接写代码发布）：",
        "【第一步 · 全量字段与含义确认】",
        "- 先读取 `examples/` 中输入/输出格式的样例、`schema.json` 及已验证取数脚本（必要时查看授权源项目源码）。",
        "- 分别用清晰表格打印出：**输入格式的全部字段**（字段名、类型、示例值、业务含义）以及**输出格式的全部字段**（字段名、类型、示例值、业务含义）。",
        "- 暂停并请我确认或修正字段含义。",
        "【第二步 · 映射关系与不确定项推荐确认】",
        "- 在我确认第一步后，输出两部分内容：",
        "  1) **明确字段映射表**：输入字段 → 输出字段 + 具体处理办法（类型/单位/时间/嵌套展开/过滤）；",
        "  2) **不确定映射与缺失字段清单**：逐项说明不确定原因，并给出你推荐的处理办法或默认值。",
        "- 暂停并请我逐项确认或调整。",
        "【第三步 · 完整方案最终确认 → 编码验收发布】",
        "- 在我确认第二步后，汇总输出一份**完整处理方案**（包含完整契约、全量字段映射、空值/零值/边界规则、配对验证样例方案），等待我最终确认。",
        "- 我确认完整方案后，再编写确定性且无副作用的 `convert(record)`（允许顶层字面量常量表，支持 1-to-1 / 1-to-N / `None` 过滤），自动跑完冒烟试转与稳定性/边界检验。",
        "- " + (
            "全部检验通过后直接按项目规范落盘发布到 `converters/` 并用 `python -m data_translator verify` 复验。"
            if auto_publish else
            "全部检验通过后向我展示转换代码与验收报告，待我确认后发布到 `converters/` 并运行 `verify`。"
        ),
    ])
    return "\n".join(lines)


def build_codex_command(root=None, *, prompt: str, profile=None,
                        sandbox="workspace-write", approval="on-request") -> tuple[list[str], dict]:
    """Build (argv, env) to launch native Codex CLI configured for the chosen profile."""
    resolved_root = Path(root).resolve() if root is not None else project_root()
    executable = codex_executable()
    name, settings = resolve_profile_config(resolved_root, profile=profile)
    env = dict(os.environ)

    cmd = [executable, "-C", str(resolved_root), "-s", sandbox, "-a", approval]
    for extra_dir in parse_reference_dirs(resolved_root):
        cmd.extend(["--add-dir", str(extra_dir)])

    provider = str(settings.get("provider", "codex")).strip().lower()
    model = str(settings.get("model", "")).strip()
    if model:
        cmd.extend(["-m", model])

    if provider == "api":
        base_url = str(settings.get("base_url", "")).strip()
        api_key = str(settings.get("api_key", "")).strip()
        api_kind = str(settings.get("api", "responses")).strip().lower()
        wire_api = "responses" if api_kind == "responses" else "chat"
        provider_id = name or "custom_relay"
        if base_url:
            cmd.extend([
                "-c", f'model_provider="{provider_id}"',
                "-c", f'model_providers.{provider_id}.name="{provider_id}"',
                "-c", f'model_providers.{provider_id}.base_url="{base_url}"',
                "-c", f'model_providers.{provider_id}.env_key="DATA_TRANSLATOR_CODEX_API_KEY"',
                "-c", f'model_providers.{provider_id}.wire_api="{wire_api}"',
            ])
        if api_key:
            env["DATA_TRANSLATOR_CODEX_API_KEY"] = api_key

    cmd.append(prompt)
    return cmd, env


def launch_codex_session(root=None, *, prompt: str, profile=None,
                         sandbox="workspace-write", approval="on-request") -> int:
    """Launch an interactive native Codex CLI session in the current terminal."""
    resolved_root = Path(root).resolve() if root is not None else project_root()
    cmd, env = build_codex_command(resolved_root, prompt=prompt, profile=profile,
                                   sandbox=sandbox, approval=approval)
    result = subprocess.run(cmd, cwd=str(resolved_root), env=env)
    return result.returncode


def _ps_quote(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _write_window_launcher(root: Path, filename: str, title: str, cmd: list[str], env: dict) -> Path:
    launcher_dir = root / ".state/launchers"
    launcher_dir.mkdir(parents=True, exist_ok=True)
    script_path = launcher_dir / filename
    lines = [
        "Remove-Item Env:TERM -ErrorAction SilentlyContinue",
        f"$Host.UI.RawUI.WindowTitle = {_ps_quote(title)}",
        f"Set-Location -LiteralPath {_ps_quote(str(root))}",
    ]
    api_key = env.get("DATA_TRANSLATOR_CODEX_API_KEY")
    if api_key:
        lines.append(f"$env:DATA_TRANSLATOR_CODEX_API_KEY = {_ps_quote(api_key)}")
    exe = _ps_quote(cmd[0])
    args = ", ".join(_ps_quote(a) for a in cmd[1:])
    lines.append(f"$codexArgs = @({args})")
    lines.append(f"& {exe} @codexArgs")
    script_path.write_text("\n".join(lines) + "\n", encoding="utf-8-sig")
    return script_path


def _spawn_windows_console(script_path: Path, cwd: Path) -> int:
    if os.name == "nt":
        ps_cmd = (
            f"$p = Start-Process -FilePath 'powershell.exe' "
            f"-ArgumentList @('-NoExit', '-ExecutionPolicy', 'Bypass', '-File', {_ps_quote(str(script_path))}) "
            f"-WorkingDirectory {_ps_quote(str(cwd))} -PassThru; Write-Output $p.Id"
        )
        out = subprocess.check_output(
            ["powershell.exe", "-NoProfile", "-Command", ps_cmd],
            text=True, encoding="utf-8", errors="replace",
        ).strip()
        return int(out.splitlines()[-1]) if out else 0
    proc = subprocess.Popen(["bash", str(script_path)], cwd=str(cwd))
    return proc.pid


def spawn_codex_windows(*, root=None, batch=None, source=None, target=None, rule="default",
                        references=(), evidence_file=None, update=False, auto_publish=False,
                        profile=None) -> dict:
    """Launch two independent native Codex CLI console windows (Intake + Conversion)."""
    resolved_root = Path(root).resolve() if root is not None else project_root()
    intake_prompt = build_intake_prompt(resolved_root, batch, references=references)
    conv_prompt = build_conversion_prompt(
        resolved_root, source, target, rule=rule, references=references,
        evidence_file=evidence_file, update=update, auto_publish=auto_publish,
    )
    intake_cmd, intake_env = build_codex_command(resolved_root, prompt=intake_prompt, profile=profile)
    conv_cmd, conv_env = build_codex_command(resolved_root, prompt=conv_prompt, profile=profile)

    intake_script = _write_window_launcher(
        resolved_root, "intake_codex.ps1", "整理 Agent - Codex CLI", intake_cmd, intake_env
    )
    conv_script = _write_window_launcher(
        resolved_root, "conversion_codex.ps1", "转换 Agent - Codex CLI", conv_cmd, conv_env
    )
    p1_pid = _spawn_windows_console(intake_script, resolved_root)
    p2_pid = _spawn_windows_console(conv_script, resolved_root)
    return {
        "engine": "codex",
        "intake_pid": p1_pid,
        "conversion_pid": p2_pid,
        "intake_cmd": intake_cmd[:-1],
        "conversion_cmd": conv_cmd[:-1],
    }
