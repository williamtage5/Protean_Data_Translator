"""Codex-CLI style interactive terminal dialogs for intake and conversion Agents."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from .errors import TranslatorError, ValidationError
from .registry import Pair
from .storage import json_text, read_json

STAGE_LABELS = {
    "model": "Agent 正在思考与分析…",
    "sampling": "正在调用已验证的取数函数补充取样…",
    "trial": "正在本机 Python 子进程中执行冒烟试转…",
    "stability": "正在执行稳定性与边界检验（不可变性/确定性/吞吐/Schema）…",
}


def _format_stage(stage):
    if isinstance(stage, str) and stage.startswith("tool:"):
        return f"Agent 正在调用工具: {stage[5:]}…"
    return STAGE_LABELS.get(stage, f"正在执行 {stage}…")


class _TerminalUI:
    """Thin terminal presenter: uses rich when interactive, plain text otherwise."""

    def __init__(self, *, input_fn=None, output_fn=None):
        self._input = input_fn if input_fn is not None else input
        self._output = output_fn
        self._console = None
        if output_fn is None and sys.stdout.isatty():
            try:
                from rich.console import Console

                self._console = Console(highlight=False)
            except ImportError:
                self._console = None

    def say(self, text=""):
        if self._output is not None:
            self._output(text)
        elif self._console is not None:
            self._console.print(text, markup=False)
        else:
            print(text, flush=True)

    def banner(self, title, lines):
        if self._console is not None:
            from rich.panel import Panel

            self._console.print(Panel("\n".join(lines), title=title, border_style="cyan", expand=False))
            return
        self.say(f"=== {title} ===")
        for line in lines:
            self.say(line)
        self.say("=" * max(24, len(title) + 8))

    def status(self, text):
        if self._console is not None:
            self._console.print(f"[dim]● {text}[/dim]")
        else:
            self.say(f"● {text}")

    def agent(self, text):
        if self._console is not None:
            self._console.print(f"[bold cyan]Agent >[/bold cyan] {text}", markup=True)
        else:
            self.say(f"Agent > {text}")

    def error(self, text):
        if self._console is not None:
            self._console.print(f"[bold red]错误 >[/bold red] {text}", markup=True)
        else:
            self.say(f"错误 > {text}")

    def success(self, text):
        if self._console is not None:
            self._console.print(f"[bold green]完成 >[/bold green] {text}", markup=True)
        else:
            self.say(f"完成 > {text}")

    def code_block(self, title, content, language="python"):
        if self._console is not None:
            from rich.panel import Panel
            from rich.syntax import Syntax

            syntax = Syntax(content, language, theme="monokai", line_numbers=True)
            self._console.print(Panel(syntax, title=title, border_style="blue"))
            return
        self.say(f"--- {title} ---")
        self.say(content)
        self.say(f"--- /{title} ---")

    def ask(self, prompt="你 > "):
        try:
            return self._input(prompt)
        except (EOFError, KeyboardInterrupt):
            return None


def _default_approver():
    return (os.environ.get("USERNAME") or os.environ.get("USER") or "cli-user").strip() or "cli-user"


def _parse_evidence_arg(raw):
    text = raw.strip()
    if not text:
        raise ValidationError("请提供配对样例 JSON 数组或 JSON 文件路径，例如 /evidence pairs.json")
    if text.startswith("["):
        try:
            data = json.loads(text)
        except ValueError as exc:
            raise ValidationError("配对样例 JSON 格式无效") from exc
    else:
        path = Path(text.strip('"').strip("'"))
        if not path.is_file():
            raise ValidationError(f"找不到配对样例文件: {path}")
        try:
            data = read_json(path)
        except (OSError, ValueError) as exc:
            raise ValidationError(f"无法读取配对样例文件: {path}") from exc
    if not isinstance(data, list):
        raise ValidationError("配对样例必须是 JSON 数组，例如 [{\"input\": {}, \"output\": {}}]")
    return data


def _select_batch(agent, ui):
    batches = agent.batches()
    if not batches:
        raise ValidationError("inbox/pending/ 下没有待整理批次（需包含 需求.md）")
    if len(batches) == 1:
        return batches[0]
    ui.agent("发现多个待整理批次，请输入编号或名称：")
    for idx, name in enumerate(batches, 1):
        ui.say(f"  {idx}. {name}")
    while True:
        choice = ui.ask("批次 > ")
        if choice is None:
            return None
        choice = choice.strip()
        if choice in batches:
            return choice
        if choice.isdigit() and 1 <= int(choice) <= len(batches):
            return batches[int(choice) - 1]
        ui.error("无效选择，请输入列表中的编号或批次名。")


def _select_formats(translator, ui):
    formats = sorted(translator.examples.catalog())
    if not formats:
        raise ValidationError("examples/ 中尚无已登记的数据格式，请先使用整理 Agent 入库样例")
    ui.agent("当前已登记的格式：")
    for idx, fmt in enumerate(formats, 1):
        ui.say(f"  {idx}. {fmt}")

    def pick(label):
        while True:
            raw = ui.ask(f"{label} > ")
            if raw is None:
                return None
            raw = raw.strip()
            if not raw:
                continue
            if raw.isdigit() and 1 <= int(raw) <= len(formats):
                return formats[int(raw) - 1]
            return raw

    source = pick("输入格式")
    if source is None:
        return None, None
    target = pick("输出格式")
    if target is None:
        return None, None
    return source, target


def _print_intake_review(state, ui):
    mapping = state.get("mapping") or []
    if mapping:
        ui.agent("入库方案摘要：")
        for item in mapping:
            ui.say(f"  - {item}")
    plan = state.get("plan") or {}
    formats = plan.get("formats") or []
    ui.say(f"待入库格式（共 {len(formats)} 种，require_fetch={plan.get('require_fetch', False)}）：")
    for item in formats:
        samples = ", ".join(item.get("samples") or []) or "(由实测取数生成)"
        fetch = item.get("fetch")
        fetch_info = f"{fetch['path']}::{fetch.get('function', 'fetch_data')}" if fetch else "无"
        ui.say(f"  * {item['id']} | 样例: {samples} | 取数: {fetch_info}")
    if plan.get("conversion_pair"):
        cp = plan["conversion_pair"]
        ui.say(f"声明转换对: {cp['source']} → {cp['target']} (rule={cp.get('rule', 'default')})")
    fetch_sources = state.get("fetch_sources") or {}
    for rel, code in fetch_sources.items():
        ui.code_block(f"待审阅取数代码: {rel}", code, "python")
    if fetch_sources:
        ui.agent("方案含取数代码。输入 /approve 确认审阅并实测入库，输入 /reject 退回，或直接输入修改意见。")
    else:
        ui.agent("输入 /approve 确认入库，输入 /reject 退回，或直接输入修改意见。")


def _active_model_label(owner):
    if owner.provider is not None:
        name = getattr(owner.provider, "profile", None) or type(owner.provider).__name__
        model = getattr(owner.provider, "model", None)
        return f"{name} ({model})" if model else str(name)
    from .providers import list_profiles

    info = list_profiles(owner.root)
    selected = owner.profile or info.get("default_profile") or "codex"
    entry = info.get("profiles", {}).get(selected)
    if entry and entry.get("model"):
        return f"{selected} ({entry['model']})"
    return selected


def run_intake_dialog(agent, batch=None, *, references=(), handoff=False, input_fn=None, output_fn=None):
    """Run the intake Agent in a Codex-CLI style interactive terminal loop."""
    ui = _TerminalUI(input_fn=input_fn, output_fn=output_fn)
    if not batch:
        batch = _select_batch(agent, ui)
        if not batch:
            return {"status": "cancelled"}
    agent.library.batch_path(batch)
    refs = list(references)
    ui.banner("整理 Agent (Intake)", [
        f"批次: {batch} | 模型: {_active_model_label(agent)}",
        f"参考文件: {', '.join(refs) if refs else '(无)'}",
        "命令: 直接输入回复 | /overlap | /approve | /reject | /plan | /code | /retry | /help | /exit",
    ])

    history = []
    allow_overlap = False
    state = None

    def analyze_once():
        ui.status("正在查重并分析批次资料…")
        return agent.analyze(
            batch, replies=history, references=refs, allow_overlap=allow_overlap,
            progress=lambda stage: ui.status(_format_stage(stage)),
        )

    while True:
        if state is None:
            try:
                state = analyze_once()
            except TranslatorError as exc:
                ui.error(str(exc))
                state = {"status": "error", "error": str(exc)}

        status = state.get("status")
        if status == "duplicate":
            ui.agent("命中已有入库样例，本批停止整理：")
            for match in state.get("matches", []):
                ui.say(f"  - {match['submitted']} -> {match['existing']} ({match['format']}, {match['match']})")
            return state

        if status == "published":
            ui.success(f"批次已入库，登记格式: {', '.join(state.get('formats', []))}（已归档: {state.get('archived')}）")
            cp = state.get("conversion_pair")
            if cp:
                rule_arg = f" --rule {cp['rule']}" if cp.get("rule", "default") != "default" else ""
                archive_folder = state.get("archive_name") or batch
                archived_dir = agent.root / ("inbox/processed" if state.get("archived") else "inbox/pending") / archive_folder
                pairs_file = archived_dir / "pairs.json"
                auto_evidence = []
                ev_arg = ""
                if pairs_file.is_file():
                    try:
                        loaded = read_json(pairs_file)
                        if isinstance(loaded, list) and loaded:
                            auto_evidence = loaded
                            ev_arg = f' --evidence-file "{pairs_file}"'
                    except (OSError, ValueError):
                        pass
                ui.agent(
                    f"已识别转换对 {cp['source']} → {cp['target']}，可直接运行:\n"
                    f"  python -m data_translator convert-agent \"{cp['source']}\" \"{cp['target']}\"{rule_arg}{ev_arg}"
                )
                if handoff:
                    go = ui.ask("是否立即进入转换 Agent 对话？[y/N] > ")
                    if go is not None and go.strip().lower() in {"y", "yes", "是"}:
                        from .generation import Translator

                        return run_conversion_dialog(
                            Translator(root=agent.root, provider=agent.provider, profile=agent.profile),
                            cp["source"], cp["target"], rule=cp.get("rule", "default"),
                            references=refs, evidence=auto_evidence,
                            input_fn=input_fn, output_fn=output_fn,
                        )
            return state

        if status == "needs_input":
            for match in state.get("matches", []):
                ui.say(f"  [重合] {match['submitted']} -> {match['existing']} ({match['format']})")
            for idx, question in enumerate(state.get("questions", []), 1):
                ui.agent(f"({idx}) {question}")
            if state.get("matches"):
                ui.say("提示: 如确认保留部分重合记录，请输入 /overlap（可附补充说明）。")
        elif status == "pending_approval":
            _print_intake_review(state, ui)
        elif status == "error":
            ui.say("提示: 可修复配置后输入 /retry 重试，或直接输入补充说明，或输入 /exit 退出。")

        raw = ui.ask("你 > ")
        if raw is None:
            ui.status("会话结束。")
            return state
        text = raw.strip()
        if not text:
            continue

        lower = text.lower()
        if lower in {"/exit", "/quit", "exit", "quit"}:
            ui.status("已退出整理 Agent。")
            return state
        if lower in {"/help", "help"}:
            ui.say("可用命令:\n"
                   "  直接输入文本   - 回复 Agent 的问题或提出修改意见\n"
                   "  /overlap [说明] - 确认保留部分重合记录并继续整理\n"
                   "  /approve [-y]  - 确认入库（含取数代码时将提示确认实测，-y 直接确认）\n"
                   "  /reject        - 退回当前入库方案\n"
                   "  /plan          - 查看完整入库方案 JSON\n"
                   "  /code          - 查看待审阅的取数代码\n"
                   "  /retry         - 重新运行当前分析\n"
                   "  /status        - 查看当前状态\n"
                   "  /exit          - 退出对话框")
            continue
        if lower == "/status":
            ui.say(f"批次: {batch} | 状态: {status} | 对话轮数: {len(history)}")
            continue
        if lower == "/retry":
            state = None
            continue
        if lower == "/plan":
            if state.get("plan"):
                ui.code_block("入库方案 JSON", json_text(state["plan"]), "json")
            else:
                ui.error("当前尚无入库方案。")
            continue
        if lower == "/code":
            fetch_sources = state.get("fetch_sources") or {}
            if fetch_sources:
                for rel, code in fetch_sources.items():
                    ui.code_block(rel, code, "python")
            else:
                ui.error("当前方案没有取数代码。")
            continue
        if lower in {"/reject", "reject"}:
            if status != "pending_approval":
                ui.error("当前没有等待确认的入库方案。")
                continue
            ui.agent("已退回当前入库方案。")
            return {"status": "rejected", "batch": batch}

        if lower == "/approve" or lower.startswith("/approve ") or (
            status == "pending_approval" and lower in {"y", "yes", "同意", "确认", "批准"}
        ):
            if status != "pending_approval":
                ui.error("当前尚未生成入库方案，无法确认入库。")
                continue
            has_fetch = bool(state.get("fetch_sources")) or any(
                item.get("fetch") for item in state.get("plan", {}).get("formats", [])
            )
            verify_fetch = False
            if has_fetch:
                auto_yes = "--verify-fetch" in lower or "-y" in lower
                if auto_yes:
                    verify_fetch = True
                else:
                    confirm = ui.ask("已审阅上述取数代码并允许运行实测？[y/N] > ")
                    if confirm is None or confirm.strip().lower() not in {"y", "yes", "是", "确认"}:
                        ui.error("未确认实测取数，已取消入库。")
                        continue
                    verify_fetch = True
            ui.status("正在校验并发布批次…")
            try:
                result = agent.publish(batch, state["plan"], state.get("fetch_sources", {}),
                                       verify_fetch=verify_fetch)
            except TranslatorError as exc:
                ui.error(f"入库失败: {exc}")
                ui.say("可直接输入修改意见让 Agent 调整方案，或输入 /retry 重新整理。")
                continue
            state = {**result, "batch": batch}
            continue

        if lower == "/overlap" or lower.startswith("/overlap "):
            allow_overlap = True
            note = text[len("/overlap"):].strip() or "确认保留重合记录。"
            history.extend({"role": "agent", "text": q} for q in state.get("questions", []))
            history.append({"role": "user", "text": note})
            state = None
            continue

        # Free-text reply to Agent (works in needs_input, pending_approval revision, or error recovery)
        history.extend({"role": "agent", "text": q} for q in state.get("questions", []))
        history.append({"role": "user", "text": text})
        state = None


def _print_conversion_review(state, preview, ui):
    if state.get("mapping"):
        ui.agent("字段映射说明：")
        for line in state["mapping"]:
            ui.say(f"  - {line}")
    if state.get("contract"):
        ui.say(f"转换契约: {state['contract']}")
    if state.get("tests_passed") is not None:
        ui.say(f"冒烟试转: 已通过 {state['tests_passed']} 个用例。")
    stability = state.get("stability")
    if isinstance(stability, dict):
        verdict = "通过" if stability.get("passed") else "发现隐患"
        ms = stability.get("batch_200_ms", 0)
        ui.say(f"稳定性检验: {verdict}（不可变={stability.get('immutability_ok')}, "
               f"确定性={stability.get('determinism_ok')}, 200条耗时={ms}ms）")
        for issue in stability.get("issues") or []:
            ui.error(f"稳定性问题: {issue}")
        if stability.get("edge_findings"):
            ui.say(f"边界空值探针提示（共 {len(stability['edge_findings'])} 项）: "
                   + ", ".join(f"{e['field']}({e['behavior']})" for e in stability["edge_findings"][:5]))
    if state.get("code"):
        ui.code_block(f"候选转换代码 ({state.get('name', 'converter')})", state["code"], "python")
    if preview is not None:
        ui.code_block("试转验证样例与预期结果", json_text(preview), "json")
        ui.agent("输入 /approve [审批人] 批准发布，输入 /reject 退回，或直接输入反馈让 Agent 重新生成。")
    else:
        ui.error("缺少原始配对样例，无法核对试转结果。请先输入 /evidence <文件路径或JSON>。")


def run_conversion_dialog(translator, input_format=None, output_format=None, *, rule="default",
                          references=(), evidence=(), update=False, auto_publish=False,
                          input_fn=None, output_fn=None):
    """Run the conversion Agent in a Codex-CLI style interactive terminal loop."""
    ui = _TerminalUI(input_fn=input_fn, output_fn=output_fn)
    if not input_format or not output_format:
        input_format, output_format = _select_formats(translator, ui)
        if not input_format or not output_format:
            return {"status": "cancelled"}

    pair = Pair(input_format, output_format, rule)
    refs = list(references)
    current_evidence = translator._evidence(evidence)
    ui.banner("转换 Agent (Conversion)", [
        f"转换对: {pair.source} → {pair.target} (rule={pair.rule}, update={update}) | 模型: {_active_model_label(translator)}",
        f"参考文件: {', '.join(refs) if refs else '(无)'} | 初始配对样例: {len(current_evidence)} 条",
        "命令: 直接输入回复 | /sample [JSON参数] | /evidence <路径或JSON> | /approve [审批人] | /reject | /code | /preview | /help | /exit",
    ])

    clarification = ""
    state = None
    preview = None

    def on_stage(stage):
        ui.status(_format_stage(stage))

    def generate_once():
        nonlocal preview
        preview = None
        result = translator.generate(
            pair.source, pair.target, rule=pair.rule, references=refs,
            evidence=current_evidence, clarification=clarification,
            update=update, progress=on_stage,
        )
        if result.get("status") == "pending_approval":
            try:
                preview = translator.preview(result["id"], evidence=current_evidence)
            except ValidationError:
                preview = None
        return result

    while True:
        if state is None:
            try:
                state = generate_once()
            except TranslatorError as exc:
                ui.error(str(exc))
                state = {"status": "error", "error": str(exc)}

        status = state.get("status")
        if status == "published":
            version = state.get("version")
            extra = f"（v{version}）" if version else ""
            ui.success(f"转换器已发布{extra}: {pair.source} → {pair.target}")
            return state

        if status == "needs_input":
            for idx, question in enumerate(state.get("questions", []), 1):
                ui.agent(f"({idx}) {question}")
            ui.say("提示: 直接输入业务说明回复；如需附配对样例，请先输入 /evidence <文件路径或JSON>。")
        elif status == "pending_approval":
            _print_conversion_review(state, preview, ui)
            stability = state.get("stability")
            stability_ok = stability is None or bool(stability.get("passed"))
            if auto_publish and preview is not None and stability_ok:
                ui.status("冒烟试转与稳定性检验均已通过，按 --auto-publish 自动落盘发布…")
                translator.approve(state["id"], approved_by="auto-publish",
                                   evidence=current_evidence, reviewed_code=state["code"])
                state = translator.status(state["id"])
                continue
        elif status == "error":
            ui.say("提示: 可修复配置后输入 /retry 重试，或直接输入补充说明，或输入 /exit 退出。")

        raw = ui.ask("你 > ")
        if raw is None:
            ui.status("会话结束。")
            return state
        text = raw.strip()
        if not text:
            continue

        lower = text.lower()
        if lower in {"/exit", "/quit", "exit", "quit"}:
            ui.status("已退出转换 Agent。")
            return state
        if lower in {"/help", "help"}:
            ui.say("可用命令:\n"
                   "  直接输入文本           - 回复 Agent 的问题或提出修改要求\n"
                   "  /sample [JSON参数]     - 用相同参数调用输入/输出已验证取数函数拉取对齐样本\n"
                   "  /evidence <路径或JSON> - 加载或更新配对样例（JSON 文件路径或 JSON 数组）\n"
                   "  /approve [审批人]      - 批准发布当前候选转换器\n"
                   "  /reject                - 退回当前候选转换器\n"
                   "  /code                  - 查看候选 Python 代码\n"
                   "  /preview               - 查看试转验证样例\n"
                   "  /retry                 - 重新运行当前生成\n"
                   "  /status                - 查看当前状态\n"
                   "  /exit                  - 退出对话框")
            continue
        if lower == "/sample" or lower.startswith("/sample "):
            arg = text[len("/sample"):].strip()
            params = None
            if arg:
                try:
                    params = json.loads(arg)
                    if not isinstance(params, dict):
                        raise ValueError
                except ValueError:
                    ui.error('参数需为 JSON 对象，例如 /sample {"trade_date": "2026-12-15", "limit": 2}')
                    continue
            try:
                aligned = translator.examples.sample_aligned_pair(pair.source, pair.target, 5, parameters=params)
            except TranslatorError as exc:
                ui.error(f"对齐取数失败: {exc}")
                continue
            ui.code_block("对齐取数结果 (输入/输出)", json_text(aligned), "json")
            src_rows = aligned["source_records"]
            dst_rows = aligned["target_records"]
            if len(src_rows) == len(dst_rows) and src_rows:
                pair_confirm = ui.ask(f"两边各取回 {len(src_rows)} 条记录，是否直接按顺序配对为验证样例？[y/N] > ")
                if pair_confirm is not None and pair_confirm.strip().lower() in {"y", "yes", "是"}:
                    current_evidence = translator._evidence(
                        [{"input": s, "output": t} for s, t in zip(src_rows, dst_rows)]
                    )
                    ui.status(f"已将 {len(current_evidence)} 条对齐取数样本设为配对样例。")
                    if status == "needs_input":
                        questions = state.get("questions", [])
                        clarification = "\n\n".join(filter(None, [clarification, *questions, "已通过双边对齐取数提交配对样例"]))
                        state = None
            continue
        if lower == "/status":
            ui.say(f"转换对: {pair.source} → {pair.target} | 状态: {status} | 配对样例: {len(current_evidence)} 条")
            continue
        if lower == "/retry":
            state = None
            continue
        if lower == "/code":
            if state.get("code"):
                ui.code_block(state.get("name", "converter"), state["code"], "python")
            else:
                ui.error("当前没有候选代码。")
            continue
        if lower == "/preview":
            if preview is not None:
                ui.code_block("试转验证样例与预期结果", json_text(preview), "json")
            else:
                ui.error("当前没有可显示的试转结果。")
            continue

        if lower == "/evidence" or lower.startswith("/evidence "):
            arg = text[len("/evidence"):].strip()
            try:
                parsed = _parse_evidence_arg(arg)
                current_evidence = translator._evidence(parsed)
            except TranslatorError as exc:
                ui.error(str(exc))
                continue
            ui.status(f"已加载 {len(current_evidence)} 条配对样例。")
            if status == "pending_approval":
                try:
                    preview = translator.preview(state["id"], evidence=current_evidence)
                except ValidationError as exc:
                    ui.error(str(exc))
                    preview = None
                continue
            # If waiting for input, immediately continue generation with the new evidence
            if status == "needs_input":
                questions = state.get("questions", [])
                clarification = "\n\n".join(filter(None, [clarification, *questions, "已提交配对样例"]))
                state = None
            continue

        if lower in {"/reject", "reject"}:
            if status != "pending_approval":
                ui.error("当前没有等待审批的候选代码。")
                continue
            translator.reject(state["id"])
            ui.agent("候选代码已退回。")
            return translator.status(state["id"])

        if lower == "/approve" or lower.startswith("/approve ") or (
            status == "pending_approval" and lower in {"y", "yes", "同意", "确认", "批准"}
        ):
            if status != "pending_approval":
                ui.error("当前没有等待审批的候选代码。")
                continue
            if preview is None:
                ui.error("请先使用 /evidence 提供原始配对样例以核对试转结果。")
                continue
            approver = text[len("/approve"):].strip() if lower.startswith("/approve") else ""
            approver = approver or _default_approver()
            try:
                translator.approve(state["id"], approved_by=approver,
                                   evidence=current_evidence, reviewed_code=state["code"])
            except TranslatorError as exc:
                ui.error(f"发布失败: {exc}")
                continue
            state = translator.status(state["id"])
            continue

        # Free-text reply: if pending_approval, reject old candidate and regenerate with feedback
        if status == "pending_approval":
            translator.reject(state["id"])
            clarification = "\n\n".join(filter(None, [clarification, f"用户修改意见: {text}"]))
            state = None
            continue

        questions = state.get("questions", [])
        clarification = "\n\n".join(filter(None, [clarification, *questions, text]))
        if len(clarification) > 12_000:
            ui.error("累计回复内容超过长度限制（12000 字符）。")
            continue
        state = None


def spawn_agent_windows(*, root=None, batch=None, source=None, target=None, rule="default",
                        references=(), evidence_file=None, update=False, profile=None):
    """Launch two independent terminal windows for the intake and conversion Agents."""
    base = [sys.executable, "-m", "data_translator"]
    if root is not None:
        base.extend(["--root", str(root)])
    if profile:
        base.extend(["--profile", profile])

    intake_cmd = [*base, "organize"]
    if batch:
        intake_cmd.append(batch)
    for ref in references:
        intake_cmd.extend(["--reference", ref])

    convert_cmd = [*base, "convert-agent"]
    if source and target:
        convert_cmd.extend([source, target])
    if rule != "default":
        convert_cmd.extend(["--rule", rule])
    for ref in references:
        convert_cmd.extend(["--reference", ref])
    if evidence_file is not None:
        convert_cmd.extend(["--evidence-file", str(evidence_file)])
    if update:
        convert_cmd.append("--update")

    creationflags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    cwd = str(Path(root).resolve()) if root is not None else None
    p1 = subprocess.Popen(intake_cmd, cwd=cwd, creationflags=creationflags)
    p2 = subprocess.Popen(convert_cmd, cwd=cwd, creationflags=creationflags)
    return {"intake_pid": p1.pid, "conversion_pid": p2.pid,
            "intake_cmd": intake_cmd, "conversion_cmd": convert_cmd}
