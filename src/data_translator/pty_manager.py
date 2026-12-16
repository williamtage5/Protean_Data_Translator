"""Windows ConPTY session manager for embedding live Codex CLI / Python Agent terminals in the web UI."""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .errors import ValidationError

HISTORY_LIMIT = 131_072  # 128 KB ring buffer per terminal slot
VALID_SLOTS = ("intake", "conversion")


@dataclass
class _SlotState:
    slot: str
    proc: Any = None
    running: bool = False
    pid: int | None = None
    label: str = ""
    profile: str = ""
    engine: str = ""
    started_at: float | None = None
    exit_code: int | None = None
    last_launch: dict[str, Any] | None = None
    history: str = ""
    subscribers: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[str | None]]] = field(default_factory=set)
    lock: threading.Lock = field(default_factory=threading.Lock)


class PtySessionManager:
    """Manage interactive PTY processes for the 'intake' and 'conversion' terminal slots."""

    def __init__(self, root: Path):
        self.root = Path(root).resolve()
        self._slots = {name: _SlotState(slot=name) for name in VALID_SLOTS}

    def _get(self, slot: str) -> _SlotState:
        if slot not in self._slots:
            raise ValidationError(f"Unknown terminal slot: {slot}")
        return self._slots[slot]

    def snapshot(self, slot: str | None = None) -> dict:
        if slot is not None:
            return self._slot_info(self._get(slot))
        return {name: self._slot_info(state) for name, state in self._slots.items()}

    @staticmethod
    def _slot_info(state: _SlotState) -> dict:
        with state.lock:
            return {
                "slot": state.slot,
                "running": state.running,
                "pid": state.pid,
                "label": state.label,
                "profile": state.profile,
                "engine": state.engine,
                "started_at": state.started_at,
                "exit_code": state.exit_code,
                "can_restart": state.last_launch is not None,
            }

    def subscribe(self, slot: str, loop: asyncio.AbstractEventLoop) -> tuple[str, asyncio.Queue[str | None]]:
        state = self._get(slot)
        queue: asyncio.Queue[str | None] = asyncio.Queue(maxsize=256)
        with state.lock:
            history = state.history
            state.subscribers.add((loop, queue))
        return history, queue

    def unsubscribe(self, slot: str, loop: asyncio.AbstractEventLoop, queue: asyncio.Queue[str | None]) -> None:
        state = self._get(slot)
        with state.lock:
            state.subscribers.discard((loop, queue))

    def _broadcast(self, state: _SlotState, chunk: str) -> None:
        with state.lock:
            combined = state.history + chunk
            if len(combined) > HISTORY_LIMIT:
                combined = combined[-HISTORY_LIMIT:]
            state.history = combined
            targets = list(state.subscribers)
        for loop, queue in targets:
            def _put(q=queue, text=chunk):
                try:
                    q.put_nowait(text)
                except asyncio.QueueFull:
                    try:
                        q.get_nowait()
                        q.put_nowait(text)
                    except Exception:
                        pass
            try:
                loop.call_soon_threadsafe(_put)
            except RuntimeError:
                pass

    def start(
        self,
        slot: str,
        cmd: list[str],
        *,
        cwd: Path | None = None,
        env: dict[str, str] | None = None,
        cols: int = 120,
        rows: int = 34,
        label: str = "",
        profile: str = "",
        engine: str = "",
    ) -> dict:
        from winpty import PtyProcess

        state = self._get(slot)
        self.stop(slot)

        run_cwd = str((cwd or self.root).resolve())
        run_env = dict(os.environ if env is None else env)
        run_env["TERM"] = "xterm-256color"
        run_env["COLORTERM"] = "truecolor"
        run_env["PYTHONIOENCODING"] = "utf-8"
        run_env["PYTHONUTF8"] = "1"
        run_env["FORCE_COLOR"] = "1"

        argv = [str(part) for part in cmd]
        dimensions = (max(10, int(rows)), max(40, int(cols)))

        try:
            proc = PtyProcess.spawn(argv, cwd=run_cwd, env=run_env, dimensions=dimensions)
        except Exception as exc:
            raise ValidationError(f"无法启动终端进程: {exc}") from None

        launch_meta = {
            "cmd": list(cmd),
            "cwd": run_cwd,
            "env": run_env,
            "cols": cols,
            "rows": rows,
            "label": label,
            "profile": profile,
            "engine": engine,
        }
        with state.lock:
            state.proc = proc
            state.running = True
            state.pid = getattr(proc, "pid", None)
            state.label = label
            state.profile = profile
            state.engine = engine
            state.started_at = time.time()
            state.exit_code = None
            state.last_launch = launch_meta
            state.history = ""

        banner = f"\x1b[36m● [{label or slot}] 已启动 (engine={engine or 'pty'}, profile={profile or 'default'})\x1b[0m\r\n"
        self._broadcast(state, banner)

        thread = threading.Thread(target=self._reader_loop, args=(state, proc), daemon=True)
        thread.start()
        return self._slot_info(state)

    def restart(self, slot: str) -> dict:
        state = self._get(slot)
        with state.lock:
            meta = dict(state.last_launch) if state.last_launch else None
        if not meta:
            raise ValidationError("该终端槽位尚无历史启动记录")
        return self.start(
            slot,
            meta["cmd"],
            cwd=Path(meta["cwd"]),
            env=meta["env"],
            cols=meta["cols"],
            rows=meta["rows"],
            label=meta["label"],
            profile=meta["profile"],
            engine=meta["engine"],
        )

    def _reader_loop(self, state: _SlotState, proc: Any) -> None:
        try:
            while True:
                try:
                    data = proc.read(4096)
                except EOFError:
                    break
                except Exception:
                    break
                if not data:
                    if not proc.isalive():
                        break
                    time.sleep(0.02)
                    continue
                if isinstance(data, bytes):
                    text = data.decode("utf-8", errors="replace")
                else:
                    text = str(data)
                self._broadcast(state, text)
        finally:
            exit_code = getattr(proc, "exitstatus", None)
            if exit_code is None:
                try:
                    exit_code = proc.wait()
                except Exception:
                    exit_code = 0
            with state.lock:
                if state.proc is proc:
                    state.running = False
                    state.exit_code = exit_code
                    state.proc = None
            self._broadcast(state, f"\r\n\x1b[90m● 会话已结束 (exit={exit_code})\x1b[0m\r\n")

    def write(self, slot: str, data: str) -> None:
        state = self._get(slot)
        with state.lock:
            proc = state.proc
            running = state.running
        if not running or proc is None:
            return
        try:
            proc.write(data)
        except Exception:
            pass

    def resize(self, slot: str, cols: int, rows: int) -> None:
        state = self._get(slot)
        with state.lock:
            proc = state.proc
            running = state.running
        if not running or proc is None:
            return
        try:
            proc.setwinsize(max(10, int(rows)), max(40, int(cols)))
        except Exception:
            pass

    def interrupt(self, slot: str) -> None:
        self.write(slot, "\x03")

    def stop(self, slot: str) -> dict:
        state = self._get(slot)
        with state.lock:
            proc = state.proc
            state.proc = None
            state.running = False
        if proc is not None:
            try:
                proc.terminate(force=True)
            except Exception:
                try:
                    proc.close()
                except Exception:
                    pass
        return self._slot_info(state)

    def shutdown(self) -> None:
        for slot in VALID_SLOTS:
            self.stop(slot)
