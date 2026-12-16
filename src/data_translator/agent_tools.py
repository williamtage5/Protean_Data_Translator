"""Autonomous Agent toolbox: multi-format data inspection, repo exploration, fetch execution, and stability checks."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from .errors import ValidationError
from .schema import infer_schema
from .storage import json_text, within

_TEXT_LIMIT = 24_000
_OUTPUT_LIMIT = 12_000

_STABILITY_WORKER = """
import copy, contextlib, io, json, sys, time

request = json.load(sys.stdin)
code = request["code"]
cases = request["cases"]
namespace = {}
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    exec(compile(code, "candidate.py", "exec"), namespace)
    convert = namespace["convert"]

    immutability_ok = True
    determinism_ok = True
    outputs = []
    for case in cases:
        raw_in = case["input"]
        before = json.dumps(raw_in, sort_keys=True, ensure_ascii=False, allow_nan=False)
        sample_in = copy.deepcopy(raw_in)
        out1 = convert(sample_in)
        after = json.dumps(sample_in, sort_keys=True, ensure_ascii=False, allow_nan=False)
        if before != after:
            immutability_ok = False
        out2 = convert(copy.deepcopy(raw_in))
        if json.dumps(out1, sort_keys=True, ensure_ascii=False, allow_nan=False) != json.dumps(out2, sort_keys=True, ensure_ascii=False, allow_nan=False):
            determinism_ok = False
        outputs.append(out1)

    # Throughput check on 200 iterations of first case
    batch_ms = 0.0
    if cases:
        sample = cases[0]["input"]
        t0 = time.perf_counter()
        for _ in range(200):
            convert(copy.deepcopy(sample))
        batch_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    # Edge-case probe: test None values on each key of first case (informational)
    edge_findings = []
    if cases and isinstance(cases[0]["input"], dict):
        base = cases[0]["input"]
        for key in list(base.keys())[:10]:
            mutated = copy.deepcopy(base)
            mutated[key] = None
            try:
                convert(mutated)
            except Exception as exc:
                edge_findings.append({"field": key, "probe": "null_value", "behavior": f"raised {type(exc).__name__}"})

print(json.dumps({
    "immutability_ok": immutability_ok,
    "determinism_ok": determinism_ok,
    "batch_200_ms": batch_ms,
    "edge_findings": edge_findings,
    "outputs": outputs,
}, ensure_ascii=False, allow_nan=False))
"""


def parse_reference_dirs(root: Path) -> list[Path]:
    """Extract existing directory paths mentioned in references/*.txt (e.g. 取数项目地址.txt)."""
    refs_dir = root / "references"
    if not refs_dir.is_dir():
        return []
    found: list[Path] = []
    seen: set[str] = set()
    # Match Windows drive paths like D:\foo\bar or POSIX paths like /opt/repo
    pattern = re.compile(r"(?:[A-Za-z]:[\\/][^\r\n\"'<>|*?\u4e00-\u9fff]+|/(?:[^\s\"'<>|*?\u4e00-\u9fff]+))")
    for txt in sorted(refs_dir.glob("*.txt")):
        try:
            content = txt.read_text(encoding="utf-8-sig", errors="replace")
        except OSError:
            continue
        for match in pattern.findall(content):
            candidate = Path(match.strip().rstrip(".,;:")).resolve()
            key = str(candidate).lower()
            if key not in seen and candidate.is_dir():
                seen.add(key)
                found.append(candidate)
    return found


def inspect_data_file(path: Path, *, sheet=None, rows: int = 5) -> dict:
    """Profile JSON, JSONL, CSV, Excel (.xlsx/.xls), or Parquet files without loading huge text into prompt."""
    path = Path(path).resolve()
    if not path.is_file():
        raise ValidationError(f"File not found: {path}")
    suffix = path.suffix.lower()
    size = path.stat().st_size
    limit = max(1, min(int(rows or 5), 20))
    info: dict = {"path": str(path), "format": suffix.lstrip(".") or "unknown", "size_bytes": size}

    if suffix == ".json":
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
        if isinstance(raw, dict):
            records = [raw]
            info["container"] = "object"
        elif isinstance(raw, list):
            records = [r for r in raw[:limit] if isinstance(r, dict)]
            info["container"] = "array"
            info["total_rows"] = len(raw)
        else:
            info["container"] = type(raw).__name__
            info["preview"] = str(raw)[:500]
            return info
        info["schema"] = infer_schema(records)
        info["sample_rows"] = records[:limit]
        return info

    if suffix == ".jsonl":
        records = []
        total = 0
        with path.open("r", encoding="utf-8-sig", errors="replace") as stream:
            for line in stream:
                line = line.strip()
                if not line:
                    continue
                total += 1
                if len(records) < limit:
                    try:
                        obj = json.loads(line)
                        if isinstance(obj, dict):
                            records.append(obj)
                    except ValueError:
                        continue
        info["total_rows"] = total
        info["schema"] = infer_schema(records)
        info["sample_rows"] = records
        return info

    if suffix == ".csv":
        try:
            import pandas as pd

            df = pd.read_csv(path, nrows=max(limit, 50))
            return _profile_dataframe(info, df, limit)
        except Exception:
            import csv

            records = []
            with path.open("r", encoding="utf-8-sig", errors="replace", newline="") as stream:
                for idx, row in enumerate(csv.DictReader(stream)):
                    if idx < limit:
                        records.append(dict(row))
                    else:
                        break
            info["schema"] = infer_schema(records)
            info["sample_rows"] = records
            return info

    if suffix in {".xlsx", ".xls"}:
        import pandas as pd

        xl = pd.ExcelFile(path)
        info["sheets"] = list(xl.sheet_names)
        chosen = sheet if sheet is not None else xl.sheet_names[0]
        info["selected_sheet"] = chosen
        df = xl.parse(chosen, nrows=max(limit, 50))
        return _profile_dataframe(info, df, limit)

    if suffix == ".parquet":
        import pandas as pd

        df = pd.read_parquet(path)
        info["total_rows"] = int(len(df))
        return _profile_dataframe(info, df.head(max(limit, 50)), limit)

    # Fallback: text snippet
    text = path.read_text(encoding="utf-8-sig", errors="replace")[:4000]
    info["text_preview"] = text
    return info


def _profile_dataframe(info: dict, df, limit: int) -> dict:
    info["columns"] = [str(c) for c in df.columns]
    info["dtypes"] = {str(c): str(dtype) for c, dtype in df.dtypes.items()}
    info["null_counts"] = {str(c): int(df[c].isna().sum()) for c in df.columns}
    sample_df = df.head(limit)
    # Convert to JSON-safe records
    sample_rows = json.loads(sample_df.to_json(orient="records", date_format="iso", force_ascii=False))
    info["sample_rows"] = sample_rows
    info["schema"] = infer_schema(sample_rows)
    return info


def run_stability_check(code: str, cases: list[dict], *, output_schema: dict | None = None, timeout: int = 30) -> dict:
    """Run smoke, immutability, determinism, schema conformance, and boundary probes in an isolated subprocess."""
    try:
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _STABILITY_WORKER],
            input=json_text({"code": code, "cases": cases}),
            capture_output=True, encoding="utf-8", timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return {"passed": False, "issues": ["Stability check timed out"]}
    except OSError as exc:
        return {"passed": False, "issues": [f"Could not launch stability runner: {exc}"]}
    if proc.returncode:
        err = (proc.stderr or proc.stdout or "").strip()[-800:]
        return {"passed": False, "issues": [f"Stability runner failed (exit {proc.returncode}): {err}"]}
    try:
        report = json.loads(proc.stdout)
    except ValueError:
        return {"passed": False, "issues": ["Stability runner returned non-JSON output"]}

    issues = []
    if not report.get("immutability_ok"):
        issues.append("convert(record) mutates the input record in place; avoid modifying input dict.")
    if not report.get("determinism_ok"):
        issues.append("convert(record) is non-deterministic across repeated calls.")

    outputs = report.pop("outputs", [])
    if output_schema and output_schema.get("fields"):
        expected_top = set(output_schema.get("top_level_fields") or [])
        emitted_rows = []
        for item in outputs:
            if isinstance(item, dict):
                emitted_rows.append(item)
            elif isinstance(item, list):
                emitted_rows.extend(r for r in item if isinstance(r, dict))
        if emitted_rows and expected_top:
            actual_top = set().union(*(r.keys() for r in emitted_rows))
            missing = sorted(expected_top - actual_top)
            if missing:
                issues.append(f"Emitted output is missing expected top-level fields: {', '.join(missing)}")

    report["issues"] = issues
    report["passed"] = not issues
    return report


class AgentToolbox:
    """Controlled high-autonomy toolbox: read/search/inspect across authorized roots, write/run in workspace or source repos."""

    def __init__(self, root: Path, workspace_id: str, *, extra_roots: list[Path] | None = None):
        self.root = Path(root).resolve()
        self.workspace = within(self.root, f".state/workspaces/{workspace_id}")
        self.workspace.mkdir(parents=True, exist_ok=True)
        self.source_dirs = parse_reference_dirs(self.root)
        for extra in extra_roots or []:
            resolved = Path(extra).resolve()
            if resolved.is_dir() and resolved not in self.source_dirs:
                self.source_dirs.append(resolved)
        self.allowed_roots = [self.root, self.workspace, *self.source_dirs]

    def _resolve_allowed(self, raw_path: str | None, *, default: Path | None = None) -> Path:
        if not raw_path:
            return default if default is not None else self.root
        candidate = Path(raw_path)
        if not candidate.is_absolute():
            candidate = (self.root / candidate).resolve()
        else:
            candidate = candidate.resolve()
        if any(candidate.is_relative_to(allowed) for allowed in self.allowed_roots):
            return candidate
        raise ValidationError(
            f"Path {raw_path!r} is outside authorized roots. "
            f"Authorized: {[str(r) for r in self.allowed_roots]}"
        )

    def execute(self, tool_name: str, raw_args: str | dict) -> dict:
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except ValueError as exc:
                return {"ok": False, "error": f"Invalid JSON tool_args: {exc}"}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            return {"ok": False, "error": "tool_args must be a JSON object"}

        try:
            handler = {
                "list_dir": self._list_dir,
                "search_text": self._search_text,
                "read_file": self._read_file,
                "inspect_data": self._inspect_data,
                "write_workspace_file": self._write_workspace_file,
                "run_python": self._run_python,
            }.get(tool_name)
            if handler is None:
                return {"ok": False, "error": f"Unknown tool: {tool_name}"}
            return {"ok": True, "tool": tool_name, "result": handler(args)}
        except (ValidationError, OSError, ValueError, TypeError, KeyError) as exc:
            return {"ok": False, "tool": tool_name, "error": str(exc)}

    def _list_dir(self, args: dict) -> dict:
        target = self._resolve_allowed(args.get("path"))
        if not target.is_dir():
            raise ValidationError(f"Not a directory: {target}")
        max_entries = max(1, min(int(args.get("max_entries", 100)), 300))
        entries = []
        for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if item.name in {".git", "__pycache__", ".venv", "venv", "node_modules"}:
                continue
            entries.append({"name": item.name, "type": "dir" if item.is_dir() else "file"})
            if len(entries) >= max_entries:
                break
        return {"path": str(target), "entries": entries}

    def _search_text(self, args: dict) -> dict:
        pattern = args.get("pattern", "")
        if not isinstance(pattern, str) or not pattern:
            raise ValidationError("search_text requires a non-empty pattern")
        target = self._resolve_allowed(args.get("path"))
        glob_expr = args.get("glob", "*.py")
        max_hits = max(1, min(int(args.get("max_hits", 40)), 100))
        regex = re.compile(pattern, re.IGNORECASE)
        hits = []
        files = [target] if target.is_file() else sorted(target.rglob(glob_expr))
        for file in files:
            if not file.is_file() or any(p in {".git", "__pycache__", ".state", "venv", ".venv"} for p in file.parts):
                continue
            if file.stat().st_size > 512_000:
                continue
            try:
                lines = file.read_text(encoding="utf-8-sig", errors="replace").splitlines()
            except OSError:
                continue
            for idx, line in enumerate(lines, 1):
                if regex.search(line):
                    hits.append({"file": str(file), "line": idx, "text": line.strip()[:240]})
                    if len(hits) >= max_hits:
                        return {"pattern": pattern, "hits": hits, "truncated": True}
        return {"pattern": pattern, "hits": hits, "truncated": False}

    def _read_file(self, args: dict) -> dict:
        target = self._resolve_allowed(args.get("path"))
        if not target.is_file():
            raise ValidationError(f"Not a file: {target}")
        start = max(1, int(args.get("start_line", 1)))
        end = max(start, int(args.get("end_line", start + 199)))
        lines = target.read_text(encoding="utf-8-sig", errors="replace").splitlines()
        selected = lines[start - 1 : end]
        content = "\n".join(f"{idx}: {line}" for idx, line in enumerate(selected, start))
        if len(content) > _TEXT_LIMIT:
            content = content[:_TEXT_LIMIT] + "\n... [truncated]"
        return {"path": str(target), "start_line": start, "end_line": min(end, len(lines)),
                "total_lines": len(lines), "content": content}

    def _inspect_data(self, args: dict) -> dict:
        target = self._resolve_allowed(args.get("path"))
        return inspect_data_file(target, sheet=args.get("sheet"), rows=int(args.get("rows", 5)))

    def _write_workspace_file(self, args: dict) -> dict:
        relative = args.get("relative_path", "")
        content = args.get("content", "")
        if not isinstance(relative, str) or not relative.strip():
            raise ValidationError("write_workspace_file requires relative_path")
        if not isinstance(content, str) or len(content) > 64_000:
            raise ValidationError("content must be a string <= 64 KB")
        dest = within(self.workspace, relative)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content, encoding="utf-8", newline="\n")
        return {"written": str(dest), "bytes": len(content.encode("utf-8"))}

    def _run_python(self, args: dict) -> dict:
        code = args.get("code", "")
        script_path = args.get("script_path", "")
        if not code and not script_path:
            raise ValidationError("run_python requires either code or script_path")
        cwd = self._resolve_allowed(args.get("cwd"), default=self.workspace)
        if not cwd.is_dir():
            raise ValidationError(f"cwd is not a directory: {cwd}")
        timeout = max(1, min(int(args.get("timeout", 30)), 60))

        env = dict(os.environ)
        extra_paths = [str(cwd), str(self.workspace)]
        raw_extra = args.get("extra_pythonpath") or []
        if isinstance(raw_extra, str):
            raw_extra = [raw_extra]
        for entry in raw_extra:
            extra_paths.append(str(self._resolve_allowed(entry)))
        if env.get("PYTHONPATH"):
            extra_paths.append(env["PYTHONPATH"])
        env["PYTHONPATH"] = os.pathsep.join(extra_paths)

        if script_path:
            target_script = self._resolve_allowed(script_path)
            if not target_script.is_file():
                raise ValidationError(f"Script not found: {target_script}")
            cmd = [sys.executable, "-B", str(target_script)]
        else:
            cmd = [sys.executable, "-B", "-c", str(code)]

        t0 = time.perf_counter()
        try:
            proc = subprocess.run(
                cmd, cwd=str(cwd), env=env, capture_output=True,
                encoding="utf-8", errors="replace", timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return {"returncode": -1, "cwd": str(cwd), "stdout": "", "stderr": f"Timed out after {timeout}s"}
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        return {
            "returncode": proc.returncode,
            "cwd": str(cwd),
            "elapsed_ms": elapsed_ms,
            "stdout": proc.stdout[:_OUTPUT_LIMIT],
            "stderr": proc.stderr[:_OUTPUT_LIMIT],
        }


TOOL_PROTOCOL_DOCS = """
Autonomous tool calling:
You may inspect files, explore authorized source repositories (listed in authorized_source_dirs),
profile Excel/Parquet/CSV/JSON data files, write scratch scripts, and run Python (including running
fetch scripts with cwd set to an authorized source project directory!) by returning:
  status = "tool_call", tool_name = "<name>", tool_args = "<JSON object string>"
Available tools:
- list_dir: {"path": "<dir>", "max_entries": 100}
- search_text: {"pattern": "<regex>", "path": "<dir_or_file>", "glob": "*.py", "max_hits": 40}
- read_file: {"path": "<file>", "start_line": 1, "end_line": 200}
- inspect_data: {"path": "<data_file>", "sheet": null, "rows": 5}
- write_workspace_file: {"relative_path": "probe.py", "content": "..."}
- run_python: {"code": "...", "script_path": "", "cwd": "<workspace_or_source_repo>", "extra_pythonpath": [], "timeout": 30}
Use tools to thoroughly understand input/output formats and verify fetch behavior before asking the user
or proposing a candidate. Only ask the user (needs_input) for genuinely ambiguous business rules.
"""
