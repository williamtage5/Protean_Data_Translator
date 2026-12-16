"""Unified local web console (FastAPI + WebSocket + pywinpty) for Data Translator."""

from __future__ import annotations

import asyncio
import json
import secrets
import sys
import time
import webbrowser
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from .codex_launcher import (
    build_codex_command,
    build_conversion_prompt,
    build_intake_prompt,
    should_use_codex_engine,
)
from .errors import TranslatorError
from .ingestion import ExampleLibrary, iter_batch_material_files, parse_batch_pair
from .providers import list_profiles
from .pty_manager import PtySessionManager
from .registry import Pair, Registry
from .runtime import translate
from .storage import identifier, project_root, read_json, within

STATIC_DIR = Path(__file__).resolve().parent / "ui_static"


def _describe_batch_folder(folder: Path, *, name: str) -> dict | None:
    note_path = folder / "需求.md"
    if not note_path.is_file():
        return None
    try:
        note_text = note_path.read_text(encoding="utf-8-sig", errors="replace").strip()
    except OSError:
        note_text = ""
    by_role: dict[str, list[str]] = {"input": [], "output": [], "materials": []}
    for role, path in iter_batch_material_files(folder):
        by_role.setdefault(role, []).append(path.relative_to(folder).as_posix())
    pairs_path = folder / "pairs.json"
    pairs_count = 0
    if pairs_path.is_file():
        try:
            loaded = read_json(pairs_path)
            if isinstance(loaded, list):
                pairs_count = len(loaded)
        except (OSError, ValueError):
            pass
    conversion_pair = None
    plan_path = folder / "_prepared/plan.json"
    if plan_path.is_file():
        try:
            plan = read_json(plan_path)
            if isinstance(plan, dict) and isinstance(plan.get("conversion_pair"), dict):
                conversion_pair = plan["conversion_pair"]
        except (OSError, ValueError):
            pass
    if conversion_pair is None:
        conversion_pair = parse_batch_pair(name)
    return {
        "name": name,
        "input_files": by_role["input"],
        "output_files": by_role["output"],
        "materials_files": by_role["materials"],
        "has_pairs": pairs_path.is_file(),
        "pairs_count": pairs_count,
        "pairs_path": str(pairs_path) if pairs_path.is_file() else None,
        "requirements_preview": note_text[:1200],
        "conversion_pair": conversion_pair,
    }


def _scan_inbox(root: Path, sub: str) -> list[dict]:
    base = root / "inbox" / sub
    if not base.is_dir():
        return []
    items = []
    if sub == "pending":
        direct = _describe_batch_folder(base, name="pending")
        if direct and (direct["input_files"] or direct["output_files"] or direct["materials_files"]):
            items.append(direct)
    for folder in sorted(base.iterdir(), key=lambda p: p.name.lower()):
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        if sub == "pending" and folder.name in {"input", "output", "materials", "_prepared"}:
            continue
        entry = _describe_batch_folder(folder, name=folder.name)
        if entry:
            items.append(entry)
    return items


def create_app(*, root=None, default_profile: str | None = None, token: str | None = None) -> FastAPI:
    resolved_root = Path(root).resolve() if root is not None else project_root()
    session_token = token or secrets.token_urlsafe(32)
    pty = PtySessionManager(resolved_root)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            pty.shutdown()

    app = FastAPI(title="Data Translator Console", lifespan=lifespan)
    app.state.token = session_token
    app.state.pty = pty
    app.state.root = resolved_root

    if STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    def require_token(request: Request) -> None:
        supplied = request.headers.get("X-UI-Token")
        if not supplied or not secrets.compare_digest(supplied.encode("utf-8"), session_token.encode("utf-8")):
            raise HTTPException(status_code=403, detail="无效的会话令牌")

    @app.get("/", response_class=HTMLResponse)
    def index():
        html = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        html = html.replace("__UI_TOKEN__", session_token)
        html = html.replace("__DEFAULT_PROFILE__", default_profile or "")
        return HTMLResponse(html, headers={"Cache-Control": "no-store"})

    @app.get("/api/overview")
    def overview(request: Request):
        require_token(request)
        library = ExampleLibrary(resolved_root)
        registry = Registry(resolved_root)
        ex_catalog = library.catalog()
        formats = []
        for fmt, entry in sorted(ex_catalog.items()):
            schema = library.format_schema(fmt)
            fetch = entry.get("fetch")
            formats.append({
                "id": fmt,
                "description": entry.get("description", ""),
                "fields": schema.get("top_level_fields", []),
                "field_count": len(schema.get("fields", {})),
                "sample_count": len(entry.get("samples", [])),
                "has_verified_fetch": bool(fetch and fetch.get("verified_at")),
                "fetch_verified_at": (fetch or {}).get("verified_at"),
            })
        converters = []
        for pair_key, entry in sorted(registry.catalog().items()):
            pair_part, _, rule = pair_key.partition("#")
            source, _, target = pair_part.partition(">")
            converters.append({
                "pair_key": pair_key,
                "source": source,
                "target": target,
                "rule": rule or "default",
                "name": entry["name"],
                "active": entry["active"],
                "versions": sorted((int(v) for v in entry["versions"]), reverse=True),
            })
        return {
            "root": str(resolved_root),
            "profiles": list_profiles(resolved_root),
            "pending_batches": _scan_inbox(resolved_root, "pending"),
            "processed_batches": _scan_inbox(resolved_root, "processed"),
            "formats": formats,
            "converters": converters,
            "terminals": pty.snapshot(),
        }

    @app.get("/api/format/{format_id:path}")
    def format_detail(format_id: str, request: Request):
        require_token(request)
        library = ExampleLibrary(resolved_root)
        try:
            entry = library.describe(format_id)
            schema = library.format_schema(format_id)
            samples = library.model_samples(format_id)
        except (TranslatorError, ValueError) as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        return {
            "id": format_id,
            "description": entry.get("description", ""),
            "schema": schema,
            "samples": samples,
            "fetch": entry.get("fetch") or entry.get("unverified_fetch"),
        }

    @app.get("/api/converter/{name}/v{version}")
    def converter_detail(name: str, version: int, request: Request):
        require_token(request)
        try:
            safe_name = identifier(name, module=True)
            directory = within(resolved_root, f"converters/{safe_name}/versions/v{version}")
            if not directory.is_dir():
                raise HTTPException(status_code=404, detail="未找到对应转换器版本")
            code = (directory / "converter.py").read_text(encoding="utf-8")
            mapping = read_json(directory / "mapping.json", [])
            contract = read_json(directory / "contract.json", "")
            metadata = read_json(directory / "metadata.json", {})
        except HTTPException:
            raise
        except (TranslatorError, ValueError, OSError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {
            "name": safe_name,
            "version": version,
            "code": code,
            "mapping": mapping,
            "contract": contract,
            "metadata": metadata,
        }

    @app.post("/api/converter/activate")
    async def activate_converter(request: Request):
        require_token(request)
        body = await request.json()
        try:
            pair = Pair(body["source"], body["target"], body.get("rule") or "default")
            version = int(body["version"])
            Registry(resolved_root).activate(pair, version)
        except (TranslatorError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, "pair": pair.key, "active": version}

    @app.post("/api/dry-run")
    async def dry_run(request: Request):
        require_token(request)
        body = await request.json()
        try:
            source = str(body["source"])
            target = str(body["target"])
            rule = str(body.get("rule") or "default")
            version = body.get("version")
            version = int(version) if version is not None and str(version).strip() != "" else None
            records = body["records"]
            if not isinstance(records, (dict, list)):
                raise ValueError("输入记录必须是 JSON 对象或对象数组")
            outputs: list[Any] = []
            t0 = time.perf_counter()
            count = translate(source, target, records, on_data=outputs.append,
                              rule=rule, version=version, root=resolved_root)
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        except (TranslatorError, ValueError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return {"ok": True, "emitted_count": count, "elapsed_ms": elapsed_ms, "outputs": outputs}

    @app.post("/api/session/intake/start")
    async def start_intake(request: Request):
        require_token(request)
        body = await request.json()
        batch = (body.get("batch") or "").strip() or None
        profile = (body.get("profile") or "").strip() or None
        engine = (body.get("engine") or "auto").strip()
        references = [r.strip() for r in (body.get("references") or []) if isinstance(r, str) and r.strip()]
        cols = int(body.get("cols") or 120)
        rows = int(body.get("rows") or 34)

        try:
            if batch:
                ExampleLibrary(resolved_root).batch_path(batch)
            use_codex = should_use_codex_engine(resolved_root, profile=profile, engine=engine, interactive_tty=True)
            if use_codex:
                prompt = build_intake_prompt(resolved_root, batch, references=references)
                cmd, env = build_codex_command(resolved_root, prompt=prompt, profile=profile)
                used_engine = "codex"
            else:
                cmd = [sys.executable, "-m", "data_translator", "--root", str(resolved_root), "organize"]
                if batch:
                    cmd.append(batch)
                if profile:
                    cmd.extend(["--profile", profile])
                for ref in references:
                    cmd.extend(["--reference", ref])
                cmd.extend(["--engine", "builtin"])
                env = None
                used_engine = "builtin"
            label = f"整理: {batch or '选择批次'}"
            info = pty.start("intake", cmd, cwd=resolved_root, env=env, cols=cols, rows=rows,
                             label=label, profile=profile or "default", engine=used_engine)
        except (TranslatorError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return info

    @app.post("/api/session/conversion/start")
    async def start_conversion(request: Request):
        require_token(request)
        body = await request.json()
        source = (body.get("source") or "").strip()
        target = (body.get("target") or "").strip()
        if not source or not target:
            raise HTTPException(status_code=400, detail="请选择输入格式与输出格式")
        rule = (body.get("rule") or "default").strip() or "default"
        profile = (body.get("profile") or "").strip() or None
        engine = (body.get("engine") or "auto").strip()
        evidence_file = (body.get("evidence_file") or "").strip() or None
        update = bool(body.get("update"))
        auto_publish = bool(body.get("auto_publish"))
        references = [r.strip() for r in (body.get("references") or []) if isinstance(r, str) and r.strip()]
        cols = int(body.get("cols") or 120)
        rows = int(body.get("rows") or 34)

        try:
            pair = Pair(source, target, rule)
            use_codex = should_use_codex_engine(resolved_root, profile=profile, engine=engine, interactive_tty=True)
            if use_codex:
                prompt = build_conversion_prompt(
                    resolved_root, pair.source, pair.target, rule=pair.rule,
                    references=references, evidence_file=evidence_file,
                    update=update, auto_publish=auto_publish,
                )
                cmd, env = build_codex_command(resolved_root, prompt=prompt, profile=profile)
                used_engine = "codex"
            else:
                cmd = [
                    sys.executable, "-m", "data_translator", "--root", str(resolved_root),
                    "convert-agent", pair.source, pair.target, "--rule", pair.rule, "--engine", "builtin",
                ]
                if profile:
                    cmd.extend(["--profile", profile])
                if evidence_file:
                    cmd.extend(["--evidence-file", evidence_file])
                if update:
                    cmd.append("--update")
                if auto_publish:
                    cmd.append("--auto-publish")
                for ref in references:
                    cmd.extend(["--reference", ref])
                env = None
                used_engine = "builtin"
            label = f"转换: {pair.source} → {pair.target}"
            info = pty.start("conversion", cmd, cwd=resolved_root, env=env, cols=cols, rows=rows,
                             label=label, profile=profile or "default", engine=used_engine)
        except (TranslatorError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        return info

    @app.post("/api/session/{slot}/stop")
    def stop_session(slot: str, request: Request):
        require_token(request)
        try:
            return pty.stop(slot)
        except TranslatorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/api/session/{slot}/interrupt")
    def interrupt_session(slot: str, request: Request):
        require_token(request)
        try:
            pty.interrupt(slot)
            return pty.snapshot(slot)
        except TranslatorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.post("/api/session/{slot}/restart")
    def restart_session(slot: str, request: Request):
        require_token(request)
        try:
            return pty.restart(slot)
        except TranslatorError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None

    @app.websocket("/ws/terminal/{slot}")
    async def terminal_ws(websocket: WebSocket, slot: str):
        supplied = websocket.query_params.get("token", "")
        if not supplied or not secrets.compare_digest(supplied.encode("utf-8"), session_token.encode("utf-8")):
            await websocket.close(code=4403)
            return
        if slot not in {"intake", "conversion"}:
            await websocket.close(code=4404)
            return
        await websocket.accept()
        loop = asyncio.get_running_loop()
        history, queue = pty.subscribe(slot, loop)

        async def sender():
            if history:
                await websocket.send_text(history)
            while True:
                chunk = await queue.get()
                if chunk is None:
                    break
                await websocket.send_text(chunk)

        send_task = asyncio.create_task(sender())
        try:
            while True:
                msg = await websocket.receive_text()
                if msg.startswith("{") and msg.endswith("}"):
                    try:
                        ctrl = json.loads(msg)
                        if isinstance(ctrl, dict) and ctrl.get("type") == "resize":
                            pty.resize(slot, int(ctrl.get("cols", 120)), int(ctrl.get("rows", 34)))
                            continue
                    except (ValueError, TypeError):
                        pass
                pty.write(slot, msg)
        except WebSocketDisconnect:
            pass
        finally:
            send_task.cancel()
            pty.unsubscribe(slot, loop, queue)

    return app


def _is_port_in_use(host: str, port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def _is_existing_ui_running(url: str) -> bool:
    from urllib.request import urlopen

    try:
        with urlopen(url, timeout=0.6) as resp:
            body = resp.read(2048).decode("utf-8", errors="ignore")
            return "Data Translator" in body
    except Exception:
        return False


def serve_ui(*, root=None, host="127.0.0.1", port=8765, open_browser=True, profile=None) -> None:
    import uvicorn

    url = f"http://{host}:{port}/"
    if _is_port_in_use(host, port):
        if _is_existing_ui_running(url):
            print(f"检测到 Protean · Data Translator 工作台已在运行: {url}", flush=True)
            print("如需重启服务，请先关闭之前运行该服务的命令行窗口。", flush=True)
            if open_browser:
                webbrowser.open_new_tab(url)
            return
        print(f"端口 {port} 已被其他程序占用，请使用其他端口启动，例如: start_ui.bat --port {port + 1}", flush=True)
        raise SystemExit(1)

    app = create_app(root=root, default_profile=profile)
    print(f"Protean · Data Translator 本地工作台已启动: {url}", flush=True)
    if open_browser:
        threading_open = __import__("threading").Timer(0.8, lambda: webbrowser.open_new_tab(url))
        threading_open.daemon = True
        threading_open.start()
    uvicorn.run(app, host=host, port=port, log_level="warning")
