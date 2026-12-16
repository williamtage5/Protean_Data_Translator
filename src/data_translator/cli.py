"""Commands for sample intake, converter generation and the offline demo."""

import argparse
import sys
from pathlib import Path

from .errors import TranslatorError
from .ingestion import ExampleLibrary
from .registry import Pair, Registry
from .runtime import translate
from .storage import json_text, read_json, within


def parser():
    command = argparse.ArgumentParser(prog="data-translator")
    command.add_argument("--root", type=Path, help="Translator project directory")
    command.add_argument("--profile", help="Model profile from config/model.local.toml (e.g. ppchat, deepseek, codex)")
    actions = command.add_subparsers(dest="action", required=True)
    actions.add_parser("demo", help="Run the bundled conversion through both local interfaces")
    actions.add_parser("examples", help="List registered sample formats")
    actions.add_parser("profiles", help="List configured model profiles")
    ui = actions.add_parser("ui", help="Launch the unified local web console with embedded Agent terminals")
    ui.add_argument("--port", type=int, default=8765)
    ui.add_argument("--no-browser", action="store_true")
    ui.add_argument("--profile", dest="sub_profile", help="Default model profile (e.g. ppchat, deepseek, codex)")
    schemas = actions.add_parser("schemas", help="Inspect inferred schemas for registered formats")
    schemas.add_argument("format_id", nargs="?")
    actions.add_parser("pairs", help="List published converters and registered format summary")
    organize = actions.add_parser("organize", help="Run the intake Agent (defaults to native Codex CLI)")
    organize.add_argument("batch", nargs="?")
    organize.add_argument("--reference", action="append", default=[])
    organize.add_argument("--profile", dest="sub_profile", help="Model profile (e.g. ppchat, deepseek, codex)")
    organize.add_argument("--engine", choices=("auto", "codex", "builtin"), default="auto",
                          help="Agent runtime engine: native codex CLI (default) or builtin Python dialog")
    convert_agent = actions.add_parser("convert-agent", help="Run the conversion Agent (defaults to native Codex CLI)")
    convert_agent.add_argument("input_format", nargs="?")
    convert_agent.add_argument("output_format", nargs="?")
    convert_agent.add_argument("--rule", default="default")
    convert_agent.add_argument("--reference", action="append", default=[])
    convert_agent.add_argument("--evidence-file", type=Path)
    convert_agent.add_argument("--update", action="store_true")
    convert_agent.add_argument("--auto-publish", action="store_true",
                               help="Automatically publish once smoke and stability checks pass")
    convert_agent.add_argument("--profile", dest="sub_profile", help="Model profile (e.g. ppchat, deepseek, codex)")
    convert_agent.add_argument("--engine", choices=("auto", "codex", "builtin"), default="auto",
                               help="Agent runtime engine: native codex CLI (default) or builtin Python dialog")
    agents = actions.add_parser("agents", help="Launch both intake and conversion Agent CLI windows")
    agents.add_argument("--batch")
    agents.add_argument("--source")
    agents.add_argument("--target")
    agents.add_argument("--rule", default="default")
    agents.add_argument("--reference", action="append", default=[])
    agents.add_argument("--evidence-file", type=Path)
    agents.add_argument("--update", action="store_true")
    agents.add_argument("--auto-publish", action="store_true")
    agents.add_argument("--profile", dest="sub_profile", help="Model profile (e.g. ppchat, deepseek, codex)")
    agents.add_argument("--engine", choices=("auto", "codex", "builtin"), default="auto",
                        help="Agent runtime engine: native codex CLI (default) or builtin Python dialog")
    for action in ("new-batch", "check-batch", "publish-batch"):
        batch = actions.add_parser(action)
        batch.add_argument("batch")
        if action == "new-batch":
            batch.add_argument("target_format", nargs="?", help="Optional output format ID (auto-names folder as <input>2<output>)")
        if action == "publish-batch":
            batch.add_argument("--plan", default="_prepared/plan.json")
            batch.add_argument("--verify-fetch", action="store_true")
    for action in ("generate", "activate", "verify"):
        pair = actions.add_parser(action)
        pair.add_argument("input_format")
        pair.add_argument("output_format")
        pair.add_argument("--rule", default="default")
        if action == "generate":
            pair.add_argument("--reference", action="append", default=[])
            pair.add_argument("--evidence-file", type=Path)
            pair.add_argument("--update", action="store_true")
            pair.add_argument("--profile", dest="sub_profile", help="Model profile (e.g. ppchat, deepseek, codex)")
        elif action == "activate":
            pair.add_argument("version", type=int)
        else:
            pair.add_argument("--version", type=int)
            pair.add_argument("--evidence-file", type=Path)
    for action in ("status", "preview", "approve", "reject"):
        task = actions.add_parser(action)
        task.add_argument("task")
        if action in ("preview", "approve"):
            task.add_argument("--evidence-file", type=Path)
        if action == "approve":
            task.add_argument("--by", required=True)
    return command


def main(argv=None):
    args = parser().parse_args(argv)
    try:
        result = execute(args)
        if result is not None:
            print(json_text(result))
        return 2 if isinstance(result, dict) and result.get("status") in {"duplicate", "needs_review"} else 0
    except (TranslatorError, ValueError, OSError, KeyError) as error:
        print(f"data-translator: {error}", file=sys.stderr)
        return 1


def execute(args):
    action = args.action
    profile = getattr(args, "sub_profile", None) or getattr(args, "profile", None)
    if action == "profiles":
        from .providers import list_profiles

        return list_profiles(args.root)
    if action == "ui":
        from .ui_server import serve_ui

        serve_ui(root=args.root, port=args.port, open_browser=not args.no_browser, profile=profile)
        return None
    if action == "agents":
        from .codex_launcher import should_use_codex_engine, spawn_codex_windows
        from .dialog import spawn_agent_windows

        if bool(args.source) != bool(args.target):
            raise ValueError("Provide both --source and --target format IDs")
        if should_use_codex_engine(args.root, profile=profile, engine=args.engine, interactive_tty=True):
            return spawn_codex_windows(
                root=args.root, batch=args.batch, source=args.source, target=args.target,
                rule=args.rule, references=args.reference, evidence_file=args.evidence_file,
                update=args.update, auto_publish=args.auto_publish, profile=profile,
            )
        return spawn_agent_windows(
            root=args.root, batch=args.batch, source=args.source, target=args.target,
            rule=args.rule, references=args.reference, evidence_file=args.evidence_file,
            update=args.update, profile=profile,
        )
    if action in {"organize", "convert-agent"}:
        from .codex_launcher import (
            build_conversion_prompt,
            build_intake_prompt,
            launch_codex_session,
            should_use_codex_engine,
        )
        from .storage import project_root

        resolved_root = Path(args.root).resolve() if args.root is not None else project_root()
        if action == "organize":
            if should_use_codex_engine(resolved_root, profile=profile, engine=args.engine):
                prompt = build_intake_prompt(resolved_root, args.batch, references=args.reference)
                launch_codex_session(resolved_root, prompt=prompt, profile=profile)
                return None
            from .dialog import run_intake_dialog
            from .intake_agent import IntakeAgent

            run_intake_dialog(IntakeAgent(args.root, profile=profile), args.batch, references=args.reference, handoff=True)
            return None
        if bool(args.input_format) != bool(args.output_format):
            raise ValueError("Provide both format IDs")
        if should_use_codex_engine(resolved_root, profile=profile, engine=args.engine):
            prompt = build_conversion_prompt(
                resolved_root, args.input_format, args.output_format, rule=args.rule,
                references=args.reference, evidence_file=args.evidence_file,
                update=args.update, auto_publish=args.auto_publish,
            )
            launch_codex_session(resolved_root, prompt=prompt, profile=profile)
            return None
        from .dialog import run_conversion_dialog
        from .generation import Translator

        evidence = read_json(args.evidence_file) if args.evidence_file is not None else []
        run_conversion_dialog(
            Translator(root=args.root, profile=profile), args.input_format, args.output_format,
            rule=args.rule, references=args.reference, evidence=evidence,
            update=args.update, auto_publish=args.auto_publish,
        )
        return None
    if action == "demo":
        from converters.person_flat_to_nested import convert

        record = {"person_id": "42", "name": "Lin", "postal_code": "00123"}
        direct = convert(record)
        results = []
        translate("demo.person.flat@1", "demo.person.nested@1", record,
                  on_data=results.append, root=args.root)
        if results != [direct]:
            raise RuntimeError("Demo entry points disagree")
        return {"direct": direct, "callback": results[0]}
    if action in {"examples", "schemas", "pairs", "new-batch", "check-batch", "publish-batch"}:
        library = ExampleLibrary(args.root)
        if action == "new-batch":
            if getattr(args, "target_format", None):
                return library.init_batch(source=args.batch, target=args.target_format)
            return library.init_batch(args.batch)
        if action == "examples":
            return library.catalog()
        if action == "schemas":
            return library.format_schema(args.format_id) if args.format_id else library.all_schemas()
        if action == "pairs":
            catalog = library.catalog()
            converters = Registry(args.root).catalog()
            return {
                "formats": {
                    fmt: {
                        "description": entry.get("description", ""),
                        "fields": library.format_schema(fmt).get("top_level_fields", []),
                        "has_verified_fetch": bool((entry.get("fetch") or {}).get("verified_at")),
                    }
                    for fmt, entry in sorted(catalog.items())
                },
                "converters": converters,
            }
        if action == "check-batch":
            duplicates = library.check_batch(args.batch)
            similar = library.find_similar(args.batch)
            state = "ready"
            if duplicates:
                state = ("duplicate" if any(item["match"] != "record_overlap" for item in duplicates)
                         else "needs_review")
            elif similar:
                state = "needs_review"
            result = {"status": state, "matches": duplicates}
            if similar:
                result["similar_formats"] = similar
            return result
        plan = read_json(within(library.batch_path(args.batch), args.plan))
        return library.publish_batch(args.batch, plan, verify_fetch=args.verify_fetch)
    if action == "activate":
        return Registry(args.root).activate(Pair(args.input_format, args.output_format, args.rule),
                                           args.version)

    from .generation import Translator

    translator = Translator(root=args.root, profile=profile)
    evidence_file = getattr(args, "evidence_file", None)
    evidence = read_json(evidence_file) if evidence_file is not None else []
    if action == "generate":
        return translator.generate(args.input_format, args.output_format, rule=args.rule,
                                   references=args.reference, evidence=evidence, update=args.update)
    if action == "verify":
        return translator.verify(args.input_format, args.output_format, rule=args.rule,
                                 version=args.version, evidence=evidence)
    if action == "status":
        return translator.status(args.task)
    if action == "preview":
        return translator.preview(args.task, evidence=evidence)
    if action == "approve":
        translator.preview(args.task, evidence=evidence)
        return translator.approve(args.task, approved_by=args.by)
    return translator.reject(args.task)
