"""Validate and trial unapproved converters in an isolated local Python subprocess."""

import ast
import json
import subprocess
import sys

from .errors import ValidationError
from .storage import identifier, json_text

_WORKER = """
import contextlib, io, json, sys
request = json.load(sys.stdin)
namespace = {}
with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
    exec(compile(request["code"], "candidate.py", "exec"), namespace)
    results = [namespace["convert"](record) for record in request["records"]]
print(json.dumps(results, allow_nan=False))
"""


def check_candidate(candidate):
    identifier(candidate["name"], module=True)
    code = candidate["code"]
    if not isinstance(code, str) or not code.strip() or len(code) > 24_000:
        raise ValidationError("Candidate code is empty or too large")
    try:
        tree = ast.parse(code)
    except SyntaxError:
        raise ValidationError("Invalid converter Python") from None
    allowed_top = (ast.FunctionDef, ast.Import, ast.ImportFrom)
    for node in tree.body:
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            continue
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            value = node.value
            if value is not None:
                try:
                    ast.literal_eval(value)
                except (ValueError, TypeError):
                    raise ValidationError("Top-level assignments must be literal constants") from None
            continue
        if not isinstance(node, allowed_top):
            raise ValidationError("Put executable conversion code inside functions")
        if isinstance(node, ast.FunctionDef) and (node.decorator_list or node.args.defaults or node.args.kw_defaults):
            raise ValidationError("Candidate functions cannot use decorators or evaluated defaults")
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "convert"]
    if len(functions) != 1:
        raise ValidationError("Candidate must define convert(record)")
    args = functions[0].args
    if len(args.posonlyargs) + len(args.args) != 1 or args.vararg or args.kwarg or args.kwonlyargs:
        raise ValidationError("Candidate must accept exactly one positional record")
    if not isinstance(candidate["mapping"], list) or not candidate["mapping"] or not all(
        isinstance(value, str) and value.strip() for value in candidate["mapping"]
    ):
        raise ValidationError("Candidate needs explicit field mappings")
    if not isinstance(candidate["contract"], str) or not candidate["contract"].strip():
        raise ValidationError("Candidate needs a contract")


class SubprocessTrialRunner:
    def __init__(self, *, executable=None, timeout=30):
        self.executable = executable
        self.timeout = timeout

    def run(self, code, records):
        args = [self.executable or sys.executable, "-I", "-B", "-c", _WORKER]
        try:
            proc = subprocess.run(
                args, input=json_text({"code": code, "records": records}),
                capture_output=True, encoding="utf-8", timeout=self.timeout,
            )
        except subprocess.TimeoutExpired:
            raise ValidationError("Converter trial timed out") from None
        except OSError:
            raise ValidationError("Python subprocess is unavailable for candidate validation") from None
        if proc.returncode:
            raise ValidationError(f"Converter trial failed (exit {proc.returncode})")
        try:
            return json.loads(proc.stdout)
        except ValueError:
            raise ValidationError("Converter trial did not produce JSON") from None


def trial(candidate, cases, runner):
    check_candidate(candidate)
    if not cases:
        raise ValidationError("A trial needs at least one independently sourced input and output pair")
    result = runner.run(candidate["code"], [case["input"] for case in cases])
    if not isinstance(result, list) or len(result) != len(cases):
        raise ValidationError("Trial output count does not match the test cases")
    for index, (actual, case) in enumerate(zip(result, cases)):
        if json_text(actual) != json_text(case["output"]):
            raise ValidationError(f"Trial output differs from expected output at case {index}")
    return result
