"""Check and publish user-submitted sample batches."""

import csv
import hashlib
import io
import json
import runpy
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from itertools import islice
from pathlib import Path
from shutil import copyfile

from .errors import ValidationError
from .registry import FormatRef, Pair, format_path
from .schema import compare_schemas, infer_schema
from .storage import identifier, json_text, lock, project_root, read_json, within, write_json

SAMPLE_TYPES = {".json", ".jsonl", ".csv", ".txt", ".xlsx", ".parquet"}
BATCH_MATERIAL_DIRS = ("input", "output", "materials")


def iter_batch_material_files(folder):
    """Yield (role, resolved_path) for files under input/, output/, or legacy materials/."""
    for role in BATCH_MATERIAL_DIRS:
        directory = within(folder, role)
        if not directory.is_dir():
            continue
        for item in sorted(directory.rglob("*")):
            if not item.is_file() or item.name == ".gitkeep":
                continue
            yield role, within(directory, item)


def records(value):
    return [dict(value)] if isinstance(value, Mapping) else value


def fetch_records(path, function, parameters, limit):
    try:
        fetch = runpy.run_path(str(path))[identifier(function, module=True)]
        response = records(fetch(**parameters))
        if isinstance(response, (str, bytes)):
            raise ValueError("Expected records")
        output = list(islice(iter(response), limit))
        if not output or not all(isinstance(item, Mapping) and item for item in output):
            raise ValueError("Expected non-empty record mappings")
        result = [dict(item) for item in output]
        json_text(result)
        return result
    except Exception as exc:
        raise ValidationError(f"Take-sample call failed ({type(exc).__name__})") from None


def read_sample(path):
    suffix = path.suffix.lower()
    if suffix == ".json":
        return read_json(path)
    if suffix == ".jsonl":
        return [json.loads(line) for line in path.read_text(encoding="utf-8-sig").splitlines()
                if line.strip()]
    if suffix == ".csv":
        return list(csv.DictReader(io.StringIO(path.read_text(encoding="utf-8-sig"))))
    if suffix in {".xlsx", ".xls"}:
        try:
            import pandas as pd

            df = pd.read_excel(path, nrows=20)
            return json.loads(df.to_json(orient="records", date_format="iso", force_ascii=False))
        except Exception:
            return None
    if suffix == ".parquet":
        try:
            import pandas as pd

            df = pd.read_parquet(path).head(20)
            return json.loads(df.to_json(orient="records", date_format="iso", force_ascii=False))
        except Exception:
            return None
    return None


def fingerprints(path):
    with path.open("rb") as stream:
        raw = hashlib.file_digest(stream, "sha256").hexdigest()
    if path.suffix.lower() != ".json":
        return {"bytes": raw}
    try:
        return {"bytes": raw, "json": hashlib.sha256(
            json_text(read_json(path)).encode("utf-8")).hexdigest()}
    except (ValueError, UnicodeError):
        return {"bytes": raw}


def record_fingerprints(path):
    if path.suffix.lower() not in {".json", ".jsonl", ".csv"}:
        return set()
    try:
        sample = records(read_sample(path))
        if not isinstance(sample, list):
            return set()
        return {hashlib.sha256(json_text(row).encode("utf-8")).hexdigest()
                for row in sample if isinstance(row, dict)}
    except (ValueError, UnicodeError):
        return set()


def usable_sample(path):
    if path.suffix.lower() not in SAMPLE_TYPES or path.stat().st_size == 0:
        raise ValidationError(f"Unsupported or empty sample file: {path.name}")
    if path.suffix.lower() in {".json", ".jsonl", ".csv"}:
        value = read_sample(path)
        if value is None or value == [] or value == {} or value == "":
            raise ValidationError(f"No data in sample file: {path.name}")
    elif path.suffix.lower() == ".txt" and not path.read_text(encoding="utf-8-sig").strip():
        raise ValidationError(f"No data in sample file: {path.name}")


def shape_matches(value, sample):
    if isinstance(sample, dict):
        return isinstance(value, dict) and all(
            key in value and shape_matches(value[key], item) for key, item in sample.items()
        )
    if isinstance(sample, list):
        return isinstance(value, list) and (
            not sample or all(any(shape_matches(item, expected) for expected in sample)
                              for item in value)
        )
    if sample is None:
        return True
    return type(value) is type(sample)


def parse_batch_pair(batch):
    """Infer {"source", "target", "rule"} from a batch directory named '<input>_2_<output>'."""
    if not isinstance(batch, str) or "_2_" not in batch:
        return None
    left, _, right = batch.partition("_2_")
    if not left or not right or "_2_" in right:
        return None
    try:
        src = str(FormatRef.parse(left))
        dst = str(FormatRef.parse(right))
        if src != dst:
            return {"source": src, "target": dst, "rule": "default"}
    except (ValueError, TypeError):
        return None
    return None


def make_pair_batch_name(source, target):
    """Build canonical '<input>_2_<output>' batch directory name from two format IDs."""
    src_ref = FormatRef.parse(source)
    dst_ref = FormatRef.parse(target)
    if src_ref.version == 1 and dst_ref.version == 1:
        return f"{src_ref.name}_2_{dst_ref.name}"
    return f"{src_ref}_2_{dst_ref}"


class ExampleLibrary:
    def __init__(self, root=None):
        self.root = Path(root).resolve() if root is not None else project_root()
        self.index = within(self.root, "examples/catalog.json")

    def catalog(self):
        return read_json(self.index, {})

    def describe(self, format_id):
        key = str(FormatRef.parse(format_id))
        try:
            return self.catalog()[key]
        except KeyError:
            raise ValidationError(f"Sample format is not registered: {key}") from None

    def model_samples(self, format_id):
        entry = self.describe(format_id)
        samples = []
        for relative in entry["samples"]:
            value = read_sample(within(self.root / "examples", relative))
            items = records(value)
            if isinstance(items, list):
                samples.extend(item for item in items if isinstance(item, dict))
            if len(samples) >= 5:
                break
        return samples[:5]

    def format_schema(self, format_id):
        entry = self.describe(format_id)
        schema_rel = entry.get("schema")
        if schema_rel:
            schema_path = within(self.root / "examples", schema_rel)
            if schema_path.is_file():
                return read_json(schema_path)
        return infer_schema(self.model_samples(format_id))

    def all_schemas(self):
        return {fmt: self.format_schema(fmt) for fmt in sorted(self.catalog())}

    def find_similar(self, batch, *, threshold=0.6):
        folder = self.batch_path(batch)
        existing_schemas = self.all_schemas()
        if not existing_schemas:
            return []
        findings = []
        for role, path in iter_batch_material_files(folder):
            if path.suffix.lower() not in {".json", ".jsonl", ".csv"}:
                continue
            try:
                sample = records(read_sample(path))
            except (ValueError, UnicodeError, OSError):
                continue
            if not isinstance(sample, list) or not sample:
                continue
            cand_schema = infer_schema(sample)
            if not cand_schema["fields"]:
                continue
            submitted = path.relative_to(folder).as_posix()
            for fmt, exist_schema in existing_schemas.items():
                diff = compare_schemas(cand_schema, exist_schema)
                if diff["exact_structure"] or diff["similarity"] >= threshold:
                    findings.append({
                        "role": role,
                        "submitted": submitted,
                        "format": fmt,
                        "match": "exact_structure" if diff["exact_structure"] else "similar_structure",
                        "similarity": diff["similarity"],
                        "added_fields": diff["added_fields"],
                        "missing_fields": diff["missing_fields"],
                        "type_diffs": diff["type_diffs"],
                    })
        findings.sort(key=lambda item: (-item["similarity"], item["submitted"], item["format"]))
        return findings

    def sample_live(self, format_id, limit, *, parameters=None):
        recipe = self.describe(format_id).get("fetch")
        if not recipe or not recipe.get("verified_at"):
            raise ValidationError(f"No verified fetch function for {format_id}")
        merged = dict(recipe.get("parameters") or {})
        if parameters:
            if not isinstance(parameters, Mapping):
                raise ValidationError("Fetch override parameters must be a JSON object")
            merged.update(parameters)
        return fetch_records(within(self.root / "examples", recipe["path"]),
                             recipe["function"], merged, limit)

    def sample_aligned_pair(self, source_format, target_format, limit=5, *, parameters=None):
        source_rows = self.sample_live(source_format, limit, parameters=parameters)
        target_rows = self.sample_live(target_format, limit, parameters=parameters)
        return {
            "source_format": str(FormatRef.parse(source_format)),
            "target_format": str(FormatRef.parse(target_format)),
            "parameters": dict(parameters or {}),
            "source_records": source_rows,
            "target_records": target_rows,
        }

    def init_batch(self, batch=None, *, source=None, target=None):
        inferred = None
        if source and target:
            src_id = str(FormatRef.parse(source))
            dst_id = str(FormatRef.parse(target))
            batch = batch or make_pair_batch_name(src_id, dst_id)
            inferred = {"source": src_id, "target": dst_id, "rule": "default"}
        if not batch or Path(batch).name != batch or batch in {".", ".."}:
            raise ValidationError("Pass a batch directory name under inbox/pending")
        if inferred is None:
            inferred = parse_batch_pair(batch)
        folder = within(self.root / "inbox/pending", batch)
        if folder.exists():
            raise ValidationError(f"Batch already exists: {batch}")
        (folder / "input").mkdir(parents=True, exist_ok=True)
        (folder / "output").mkdir(parents=True, exist_ok=True)
        template_note = within(self.root, "inbox/_template/需求.md")
        note_dest = folder / "需求.md"
        if template_note.is_file():
            content = template_note.read_text(encoding="utf-8-sig")
            if inferred:
                content = content.replace("`输入格式 ID` → `输出格式 ID`", f"`{inferred['source']}` → `{inferred['target']}`")
                content = content.replace("例如 `ddb.cffex.depth@1`", f"`{inferred['source']}`")
                content = content.replace("例如 `rates.cffex.depth@1`", f"`{inferred['target']}`")
            note_dest.write_text(content, encoding="utf-8")
        else:
            note_dest.write_text("# 本批次整理需求\n", encoding="utf-8")
        result = {
            "batch": batch,
            "path": str(folder),
            "input_dir": str(folder / "input"),
            "output_dir": str(folder / "output"),
            "requirements": str(note_dest),
        }
        if inferred:
            result["conversion_pair"] = inferred
        return result

    def batch_path(self, batch):
        if batch in {".", "pending"}:
            folder = within(self.root, "inbox/pending")
            note = within(folder, "需求.md")
            if not note.is_file() or not note.read_text(encoding="utf-8-sig").strip():
                raise ValidationError("The batch needs a non-empty 需求.md")
            return folder
        if not batch or Path(batch).name != batch or batch in {".", ".."}:
            raise ValidationError("Pass a batch directory name under inbox/pending")
        folder = within(self.root / "inbox/pending", batch)
        note = within(folder, "需求.md")
        if not note.is_file() or not note.read_text(encoding="utf-8-sig").strip():
            raise ValidationError("The batch needs a non-empty 需求.md")
        return folder

    def check_batch(self, batch):
        folder = self.batch_path(batch)
        return self._duplicates(folder, self.catalog())

    def _duplicates(self, folder, catalog):
        known = {}
        known_records = {}
        for format_id, entry in catalog.items():
            for sample in entry["samples"]:
                path = within(self.root / "examples", sample)
                for kind, value in fingerprints(path).items():
                    known.setdefault((kind, value), []).append((format_id, sample))
                for value in record_fingerprints(path):
                    known_records.setdefault(value, []).append((format_id, sample))
        matches = {}
        for _role, path in iter_batch_material_files(folder):
            if path.suffix.lower() not in SAMPLE_TYPES:
                continue
            submitted = path.relative_to(folder).as_posix()
            for value in record_fingerprints(path):
                for format_id, sample in known_records.get(value, []):
                    matches[(submitted, format_id, sample)] = "record_overlap"
            for kind, value in fingerprints(path).items():
                for format_id, sample in known.get((kind, value), []):
                    matches[(submitted, format_id, sample)] = kind
        return [{"submitted": submitted, "format": format_id, "existing": f"examples/{sample}",
                 "match": kind} for (submitted, format_id, sample), kind in sorted(matches.items())]

    def publish_batch(self, batch, plan, *, verify_fetch=False):
        folder = self.batch_path(batch)
        with lock(self.root, "examples"):
            catalog = self.catalog()
            formats = plan["formats"]
            amend = plan.get("supplement_existing")
            duplicates = self._duplicates(folder, catalog)
            confirmed = [match for match in duplicates if match["match"] != "record_overlap"]
            overlaps = [match for match in duplicates if match["match"] == "record_overlap"]
            applies_to_amendment = amend and all(match["format"] == amend for match in confirmed)
            if confirmed and not applies_to_amendment:
                return {"status": "duplicate", "matches": duplicates}
            if overlaps and plan.get("allow_record_overlap") is not True:
                return {"status": "needs_review", "matches": overlaps}
            if amend and (amend not in catalog or len(formats) != 1 or formats[0]["id"] != amend):
                raise ValidationError("Supplement one explicitly identified registered format")
            if not formats:
                raise ValidationError("A batch must publish at least one sample format")
            seen = set()
            assets = []
            duplicated_files = {match["submitted"] for match in confirmed}
            duplicated_hashes = {hash_value for relative in duplicated_files
                                 for hash_value in fingerprints(within(folder, relative)).items()}
            for item in formats:
                if amend:
                    item = dict(item, samples=[
                        relative for relative in item.get("samples", [])
                        if not duplicated_hashes.intersection(fingerprints(within(folder, relative)).items())
                    ])
                format_id = str(FormatRef.parse(item["id"]))
                if format_id in seen:
                    raise ValidationError(f"Repeated format in batch plan: {format_id}")
                seen.add(format_id)
                assets.append(self._prepare(folder, format_id, item, catalog.get(format_id),
                                            verify_fetch, bool(plan.get("require_fetch"))))
            pair_spec = plan.get("conversion_pair")
            normalized_pair = None
            if pair_spec is not None:
                if not isinstance(pair_spec, dict) or not pair_spec.get("source") or not pair_spec.get("target"):
                    raise ValidationError("conversion_pair must specify source and target format IDs")
                pair_obj = Pair(pair_spec["source"], pair_spec["target"], pair_spec.get("rule") or "default")
                available = set(catalog) | seen
                if pair_obj.source not in available or pair_obj.target not in available:
                    raise ValidationError("conversion_pair formats must be published in this batch or already registered")
                normalized_pair = {"source": pair_obj.source, "target": pair_obj.target, "rule": pair_obj.rule}
            for format_id, entry, files in assets:
                for destination, source in files:
                    destination.parent.mkdir(parents=True, exist_ok=True)
                    if isinstance(source, Path):
                        copyfile(source, destination)
                    else:
                        write_json(destination, source)
                catalog[format_id] = entry
            write_json(self.index, catalog)
            is_root_pending = folder == within(self.root, "inbox/pending")
            if normalized_pair is not None:
                archive_base = make_pair_batch_name(normalized_pair["source"], normalized_pair["target"])
            elif is_root_pending:
                archive_base = "_and_".join(FormatRef.parse(fid).name for fid in sorted(seen)[:2]) or "batch"
            else:
                archive_base = batch
            archived = within(self.root / "inbox/processed", archive_base)
            if archived.exists():
                stamp = datetime.now(UTC).strftime("%Y%m%d_%H%M%S")
                archived = within(self.root / "inbox/processed", f"{archive_base}_{stamp}")
                if archived.exists():
                    archived = within(self.root / "inbox/processed", f"{archive_base}_{stamp}_{uuid.uuid4().hex[:6]}")
            result = {"status": "published", "formats": sorted(seen), "archived": True, "archive_name": archived.name}
            if normalized_pair is not None:
                result["conversion_pair"] = normalized_pair
            try:
                archived.parent.mkdir(parents=True, exist_ok=True)
                if is_root_pending:
                    archived.mkdir(parents=True, exist_ok=True)
                    for name in ("input", "output", "materials", "_prepared", "需求.md", "pairs.json"):
                        src_item = folder / name
                        if src_item.exists():
                            src_item.rename(archived / name)
                    # Reset clean empty pending workspace for next task
                    (folder / "input").mkdir(parents=True, exist_ok=True)
                    (folder / "output").mkdir(parents=True, exist_ok=True)
                    template_note = within(self.root, "inbox/_template/需求.md")
                    if template_note.is_file():
                        copyfile(template_note, folder / "需求.md")
                else:
                    folder.rename(archived)
            except OSError:
                result["archived"] = False
                result["archive_name"] = batch
            return result

    def _prepare(self, folder, format_id, item, existing, verify_fetch, require_fetch):
        asset = format_path(self.root, format_id)
        revision = uuid.uuid4().hex
        examples = self.root / "examples"
        entry = dict(existing or {"samples": []})
        if "description" in item:
            entry["description"] = item["description"]
        staged = []
        sample_paths = [within(folder, relative) for relative in item.get("samples", [])]
        for sample in sample_paths:
            usable_sample(sample)
            destination = asset / "samples" / f"{fingerprints(sample)['bytes']}{sample.suffix.lower()}"
            relative = destination.relative_to(examples).as_posix()
            if relative not in entry["samples"]:
                staged.append((destination, sample))
                entry["samples"] = [*entry["samples"], relative]
        recipe = item.get("fetch")
        if require_fetch and not recipe:
            raise ValidationError(f"A fetch recipe is required for {format_id}")
        if require_fetch and not verify_fetch:
            raise ValidationError(f"Actual fetch verification is still required for {format_id}")
        if recipe:
            source = within(folder, recipe["path"])
            function = identifier(recipe.get("function", "fetch_data"), module=True)
            parameters = recipe.get("parameters", {})
            destination = asset / "fetch" / revision / "fetch.py"
            if source.suffix.lower() != ".py" or not source.is_file():
                raise ValidationError("Fetch recipes must point to a Python file")
            registration = {"path": destination.relative_to(examples).as_posix(),
                            "function": function, "parameters": parameters,
                            "environment": recipe.get("environment", "")}
            if verify_fetch:
                output = fetch_records(source, function, parameters, 5)
                templates = [record for path in sample_paths
                             for record in (records(read_sample(path)) or [])
                             if isinstance(record, dict)]
                if templates and not all(any(shape_matches(row, template)
                                             for template in templates) for row in output):
                    raise ValidationError(f"Fetch results do not match samples for {format_id}")
                registration["verified_at"] = datetime.now(UTC).isoformat()
                if not entry["samples"] or item.get("save_fetched_sample"):
                    path = asset / "samples" / f"verified_{revision}.json"
                    staged.append((path, output))
                    entry["samples"] = [*entry["samples"], path.relative_to(examples).as_posix()]
                fetched_rows = output
            else:
                fetched_rows = []
            staged.append((destination, source))
            entry["fetch" if verify_fetch else "unverified_fetch"] = registration
            if verify_fetch:
                entry.pop("unverified_fetch", None)
        else:
            fetched_rows = []
        if not entry["samples"]:
            raise ValidationError(f"At least one data sample is required for {format_id}")
        schema_records = []
        for path in sample_paths:
            sample_data = records(read_sample(path))
            if isinstance(sample_data, list):
                schema_records.extend(r for r in sample_data if isinstance(r, dict))
        schema_records.extend(r for r in fetched_rows if isinstance(r, dict))
        if schema_records:
            schema_doc = infer_schema(schema_records)
            schema_path = asset / "schema.json"
            staged.append((schema_path, schema_doc))
            entry["schema"] = schema_path.relative_to(examples).as_posix()
            entry["fields"] = schema_doc["top_level_fields"]
        return format_id, entry, staged
