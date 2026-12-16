"""Generate, validate and approve converters separately from normal runtime."""

import hashlib
from pathlib import Path

from .agent_tools import TOOL_PROTOCOL_DOCS, AgentToolbox, run_stability_check
from .errors import ConverterNotFoundError, ValidationError
from .ingestion import ExampleLibrary
from .providers import ModelProvider, configured_provider
from .registry import Pair, Registry
from .runtime import dispatch
from .storage import identifier, json_text, lock, read_json, within, write_json
from .validation import SubprocessTrialRunner, trial


class Translator:
    def __init__(self, *, root=None, provider: ModelProvider | None = None, trial_runner=None, profile=None):
        self.registry = Registry(root)
        self.root = self.registry.root
        self.examples = ExampleLibrary(self.root)
        self.provider = provider
        self.profile = profile
        self.runner = trial_runner if trial_runner is not None else SubprocessTrialRunner()

    def translate(self, input_format, output_format, data, *, on_data, rule="default",
                  interactive=True, references=(), evidence=(), reviewer=None, mode="dev"):
        if mode not in {"dev", "strict"}:
            raise ValidationError("mode must be 'dev' or 'strict'")
        pair = Pair(input_format, output_format, rule)
        try:
            entry = self.registry.lookup(pair)
        except ConverterNotFoundError:
            if mode == "strict":
                raise
            task = self.generate(pair.source, pair.target, rule=pair.rule,
                                 references=references, evidence=evidence)
            if task["status"] == "published":
                entry = self.registry.lookup(pair)
            elif task["status"] == "pending_approval" and interactive:
                say_yes = reviewer if reviewer is not None else self._confirm
                if say_yes(task, self.preview(task["id"], evidence=evidence)):
                    self.approve(task["id"], approved_by="interactive")
                    entry = self.registry.lookup(pair)
                else:
                    return task
            else:
                return task
        return dispatch(self.registry.load(entry), data, on_data)

    def generate(self, input_format, output_format, *, rule="default", references=(), evidence=(),
                 update=False, clarification="", progress=None):
        report = progress if progress is not None else lambda stage: None
        pair = Pair(input_format, output_format, rule)
        task_id = hashlib.sha256(pair.key.encode()).hexdigest()[:24]
        path = self._task_path(task_id)
        with lock(self.root, "generation-" + task_id, timeout=900):
            old = read_json(path, {})
            if pair.key in self.registry.catalog() and not update:
                return {"id": task_id, "status": "published", "pair": pair.key}
            if old.get("status") == "pending_approval" and old["update"] == update:
                return self.status(task_id)
            source_samples = self.examples.model_samples(pair.source)
            target_samples = self.examples.model_samples(pair.target)
            evidence = self._evidence(evidence)
            toolbox = AgentToolbox(self.root, f"conv-{task_id}")
            input_schema = self.examples.format_schema(pair.source)
            output_schema = self.examples.format_schema(pair.target)
            context = {
                "source": pair.source, "target": pair.target, "rule": pair.rule,
                "input_samples": source_samples, "output_samples": target_samples,
                "input_schema": input_schema, "output_schema": output_schema,
                "paired_examples": evidence, "references": self._references(references),
                "live_samples": [], "sample_limit": 5, "samples_remaining": 2,
                "user_clarification": clarification,
                "authorized_source_dirs": [str(d) for d in toolbox.source_dirs],
                "workspace_dir": str(toolbox.workspace),
                "tool_history": [],
            }
            instructions = within(self.root, ".agents/skills/generate-converter/SKILL.md").read_text(
                encoding="utf-8-sig"
            ) + TOOL_PROTOCOL_DOCS
            state = {"id": task_id, "source": pair.source, "target": pair.target,
                     "rule": pair.rule, "update": update}
            provider = self.provider if self.provider is not None else configured_provider(self.root, profile=self.profile)
            sample_count = 0
            tool_steps = 0
            repair_count = 0
            max_repairs = 3 if isinstance(self.runner, SubprocessTrialRunner) else 1
            while True:
                report("model")
                answer = provider.propose(instructions, context)
                status = answer.get("status")
                if status == "tool_call":
                    if tool_steps >= 16:
                        return self._needs_input(path, state, ["工具探索已达上限，请补充业务规则或配对样例。"])
                    tool_steps += 1
                    tool_name = answer.get("tool_name", "")
                    tool_args = answer.get("tool_args", "{}")
                    report(f"tool:{tool_name}")
                    tool_output = toolbox.execute(tool_name, tool_args)
                    context["tool_history"].append({
                        "step": tool_steps, "tool": tool_name, "args": tool_args, "output": tool_output,
                    })
                    continue
                if status == "sample":
                    requested = answer.get("format")
                    if sample_count == 2 or requested not in {pair.source, pair.target, "both"}:
                        return self._needs_input(path, state, ["Provide paired examples for this conversion."])
                    sample_count += 1
                    report("sampling")
                    try:
                        if requested == "both":
                            aligned = self.examples.sample_aligned_pair(pair.source, pair.target, 5)
                            context["live_samples"].append({"format": "both", **aligned})
                        else:
                            observations = self.examples.sample_live(requested, 5)
                            context["live_samples"].append({"format": requested, "records": observations})
                    except ValidationError:
                        return self._needs_input(path, state, [
                            f"Provide paired examples or a usable verified fetch method for {requested}."
                        ])
                    context["samples_remaining"] = 2 - sample_count
                    continue
                if status == "needs_input":
                    questions = answer.get("questions")
                    if not isinstance(questions, list) or not questions or not all(
                        isinstance(question, str) and question.strip() for question in questions
                    ):
                        questions = ["Provide paired examples that resolve the mapping."]
                    return self._needs_input(path, state, questions[:5])
                if status != "candidate":
                    raise ValidationError("Provider returned an unknown generation response")
                try:
                    candidate, cases = self._candidate(answer, source_samples, target_samples, evidence)
                    report("trial")
                    trial(candidate, cases, self.runner)
                except ValidationError as exc:
                    if repair_count >= max_repairs or str(exc).startswith("Python subprocess"):
                        raise
                    context["validation_feedback"] = str(exc)
                    repair_count += 1
                    continue
                stability = None
                if isinstance(self.runner, SubprocessTrialRunner):
                    report("stability")
                    stability = run_stability_check(candidate["code"], cases, output_schema=output_schema)
                    if not stability["passed"] and repair_count < max_repairs:
                        context["stability_feedback"] = stability["issues"]
                        repair_count += 1
                        continue
                state.update(status="pending_approval", candidate=candidate,
                             tests_passed=len(cases), trial_digest=self._case_digest(cases))
                if stability is not None:
                    state["stability"] = stability
                write_json(path, state)
                return self.status(task_id)

    def preview(self, task_id, *, evidence=()):
        state = self._pending(task_id)
        candidate = state["candidate"]
        try:
            cases = self._resolve_cases(candidate["cases"], self.examples.model_samples(state["source"]),
                                        self.examples.model_samples(state["target"]), self._evidence(evidence))
        except (ValueError, IndexError, TypeError) as exc:
            raise ValidationError("Supply the original paired evidence to preview this task") from exc
        if self._case_digest(cases) != state["trial_digest"]:
            raise ValidationError("The reviewed trial evidence changed. Reject and generate again.")
        # The isolated trial already established exact equality with these expected records.
        return cases

    def verify(self, input_format, output_format, *, rule="default", version=None, evidence=()):
        pair = Pair(input_format, output_format, rule)
        entry = self.registry.lookup(pair)
        version = entry["active"] if version is None else version
        converter = self.registry.load(entry, version)
        name = identifier(entry["name"], module=True)
        directory = within(self.root, f"converters/{name}/versions/v{version}")
        case_refs = read_json(directory / "cases.json")
        try:
            cases = self._resolve_cases(case_refs, self.examples.model_samples(pair.source),
                                        self.examples.model_samples(pair.target), self._evidence(evidence))
        except (ValueError, IndexError, TypeError) as exc:
            raise ValidationError("Supply the original paired evidence to verify this version") from exc
        for index, case in enumerate(cases):
            try:
                matches = json_text(converter(case["input"])) == json_text(case["output"])
            except Exception:
                matches = False
            if not matches:
                raise ValidationError(f"Published converter failed regression case {index}")
        return {"name": name, "version": version, "tests_passed": len(cases)}

    def approve(self, task_id, *, approved_by, evidence=(), reviewed_code=None):
        task_id = self._task_path(task_id).stem
        with lock(self.root, "generation-" + task_id, timeout=900):
            state = self._pending(task_id)
            if reviewed_code is not None:
                if state["candidate"]["code"] != reviewed_code:
                    raise ValidationError("Candidate changed. Review it again before approving.")
                self.preview(task_id, evidence=evidence)
            pair = Pair(state["source"], state["target"], state["rule"])
            entry = self.registry.publish(pair, state["candidate"], update=state["update"],
                                          approval=approved_by)
            state.update(status="published", version=entry["active"])
            state.pop("candidate")
            write_json(self._task_path(task_id), state)
            return entry

    def reject(self, task_id):
        task_id = self._task_path(task_id).stem
        with lock(self.root, "generation-" + task_id, timeout=900):
            state = self._pending(task_id)
            state.pop("candidate")
            state["status"] = "rejected"
            write_json(self._task_path(task_id), state)

    def status(self, task_id):
        path = self._task_path(task_id)
        if not path.is_file():
            raise ValidationError(f"Unknown generation task: {task_id}")
        state = read_json(path)
        candidate = state.pop("candidate", None)
        if candidate:
            state.update(name=candidate["name"], mapping=candidate["mapping"],
                         contract=candidate["contract"], code=candidate["code"])
        return state

    def _pending(self, task_id):
        state = read_json(self._task_path(task_id), {})
        if state.get("status") != "pending_approval":
            raise ValidationError("Task is not awaiting approval")
        return state

    def _task_path(self, task_id):
        if not isinstance(task_id, str) or len(task_id) != 24 or any(
            char not in "0123456789abcdef" for char in task_id
        ):
            raise ValidationError("Invalid generation task ID")
        return within(self.root, f".state/tasks/{task_id}.json")

    def _references(self, paths):
        references = []
        root = self.root / "references"
        for relative in paths:
            path = within(root, Path(relative))
            if not path.is_file() or path.stat().st_size > 32_000:
                raise ValidationError("Explicit reference must be a text file of at most 32 KB")
            references.append({"path": path.relative_to(root.resolve()).as_posix(),
                               "text": path.read_text(encoding="utf-8-sig")})
        return references

    @staticmethod
    def _evidence(evidence):
        evidence = list(evidence)
        if len(evidence) > 10:
            raise ValidationError("Pass at most ten explicit paired examples")

        def valid_output(value):
            return (
                value is None
                or isinstance(value, dict)
                or (isinstance(value, list) and all(isinstance(item, dict) for item in value))
            )

        if not all(isinstance(case, dict) and isinstance(case.get("input"), dict)
                   and "output" in case and valid_output(case["output"]) for case in evidence):
            raise ValidationError("Evidence must contain input mapping and output mapping, list of mappings, or null")
        return [{"input": case["input"], "output": case["output"]} for case in evidence]

    @classmethod
    def _candidate(cls, answer, inputs, outputs, evidence):
        try:
            selected = answer["pairs"]
            if not isinstance(selected, list) or len(selected) > 10:
                raise ValueError("Invalid trial references")
            references = [{"evidence": index} for index in range(len(evidence))]
            references.extend({"input": pair["input"], "output": pair["output"]} for pair in selected)
            cases = cls._resolve_cases(references, inputs, outputs, evidence)
            candidate = {key: answer[key] for key in ("name", "code", "mapping", "contract")}
            candidate["cases"] = references
            return candidate, cases
        except (KeyError, TypeError, IndexError, ValueError):
            raise ValidationError("Candidate contains invalid sample or code references") from None

    @staticmethod
    def _resolve_cases(references, inputs, outputs, evidence):
        def at(items, index):
            if type(index) is not int or index < 0:
                raise ValueError("Invalid sample index")
            return items[index]

        return [at(evidence, ref["evidence"]) if "evidence" in ref else
                {"input": at(inputs, ref["input"]), "output": at(outputs, ref["output"])}
                for ref in references]

    @staticmethod
    def _case_digest(cases):
        return hashlib.sha256(json_text(cases).encode()).hexdigest()

    @staticmethod
    def _needs_input(path, state, questions):
        state.update(status="needs_input", questions=questions)
        write_json(path, state)
        return state

    @staticmethod
    def _confirm(task, cases):
        print(json_text({"name": task["name"], "mapping": task["mapping"],
                         "contract": task["contract"], "verified_trials": cases}))
        try:
            return input("Approve this converter? [y/N] ").strip().lower() in {"y", "yes"}
        except EOFError:
            return False
