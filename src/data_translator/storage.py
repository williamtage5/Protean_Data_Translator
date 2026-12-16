import json
import os
import re
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path


def project_root():
    configured = os.environ.get("DATA_TRANSLATOR_HOME")
    if configured:
        return Path(configured).resolve()
    checkout = Path(__file__).resolve().parents[2]
    return checkout if (checkout / "pyproject.toml").is_file() else Path(__file__).parent.parent


def identifier(value, *, module=False):
    pattern = r"[a-z][a-z0-9_]*" if module else r"[a-z][a-z0-9_.-]*"
    if not isinstance(value, str) or not re.fullmatch(pattern, value) or value.endswith("."):
        raise ValueError(f"Invalid identifier: {value!r}")
    reserved = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(10)),
                *(f"lpt{i}" for i in range(10))}
    if reserved.intersection(value.split(".")):
        raise ValueError("Reserved identifier")
    return value


def within(root, path):
    root = Path(root).resolve()
    candidate = (root / path).resolve()
    if not candidate.is_relative_to(root):
        raise ValueError("Path must stay within its assigned directory")
    return candidate


def read_json(path, default=None):
    if default is not None and not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def json_text(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, indent=2)


def atomic_text(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        dir=path.parent, encoding="utf-8", mode="w", newline="\n", delete=False
    ) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(value)
        except BaseException:
            stream.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path, value):
    atomic_text(path, json_text(value) + "\n")


@contextmanager
def lock(root, key, *, timeout=10):
    lock_dir = within(root, ".state/locks")
    lock_dir.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(lock_dir / (identifier(key) + ".sqlite3"), timeout=timeout)
    try:
        connection.execute("BEGIN EXCLUSIVE")
        yield
    finally:
        connection.close()

