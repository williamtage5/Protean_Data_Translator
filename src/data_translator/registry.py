import hashlib
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from types import ModuleType

from .errors import ConverterNotFoundError, ValidationError
from .storage import atomic_text, identifier, lock, project_root, read_json, within, write_json


@dataclass(frozen=True)
class FormatRef:
    name: str
    version: int

    def __post_init__(self):
        identifier(self.name)
        if type(self.version) is not int or self.version < 1:
            raise ValueError("Format versions must be positive integers")

    @classmethod
    def parse(cls, value):
        name, separator, version = value.rpartition("@")
        return cls(name, int(version)) if separator else cls(value, 1)

    def __str__(self):
        return f"{self.name}@{self.version}"


@dataclass(frozen=True)
class Pair:
    source: str
    target: str
    rule: str = "default"

    def __post_init__(self):
        object.__setattr__(self, "source", str(FormatRef.parse(self.source)))
        object.__setattr__(self, "target", str(FormatRef.parse(self.target)))
        identifier(self.rule)

    @property
    def key(self):
        return f"{self.source}>{self.target}#{self.rule}"


def format_path(root, format_id):
    ref = FormatRef.parse(format_id)
    return within(root, f"examples/{ref.name}/v{ref.version}")


def digest(code):
    normalized = code.replace("\r\n", "\n")
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


@lru_cache(maxsize=256)
def load_approved_code(path, module_name, expected_digest):
    code = path.read_text(encoding="utf-8")
    if digest(code) != expected_digest:
        raise ValidationError(f"Published converter integrity check failed for {module_name}")
    module = ModuleType(module_name)
    module.__file__ = str(path)
    # Approval allows this immutable version to run in the calling application.
    exec(compile(code, str(path), "exec"), module.__dict__)
    return module.convert


class Registry:
    def __init__(self, root=None):
        self.root = Path(root).resolve() if root is not None else project_root()
        self.path = within(self.root, "converters/catalog.json")

    def catalog(self):
        return read_json(self.path, {})

    def lookup(self, pair):
        try:
            return self.catalog()[pair.key]
        except KeyError:
            raise ConverterNotFoundError(f"No published converter for {pair.key}") from None

    def load(self, entry, version=None):
        version = entry["active"] if version is None else version
        if type(version) is not int or str(version) not in entry["versions"]:
            raise ConverterNotFoundError(f"Unknown converter version {version}")
        name = identifier(entry["name"], module=True)
        path = within(self.root, f"converters/{name}/versions/v{version}/converter.py")
        module_name = f"converters.{name}.versions.v{version}.converter"
        return load_approved_code(path, module_name, entry["versions"][str(version)])

    def by_name(self, name):
        for entry in self.catalog().values():
            if entry["name"] == name:
                return self.load(entry)
        raise ConverterNotFoundError(f"No published converter named {name}")

    def publish(self, pair, candidate, *, update=False, approval):
        from datetime import UTC, datetime

        name = identifier(candidate["name"], module=True)
        if not approval:
            raise ValidationError("Explicit approval is required")
        with lock(self.root, "converters"):
            catalog = self.catalog()
            entry = catalog.get(pair.key)
            if entry and not update:
                return entry
            if entry:
                name = entry["name"]
            elif any(item["name"] == name for item in catalog.values()):
                raise ValidationError(f"Converter name already in use: {name}")
            base = within(self.root, f"converters/{name}")
            versions = dict(entry["versions"]) if entry else {}
            version = max((int(number) for number in versions), default=0) + 1
            directory = base / "versions" / f"v{version}"
            for parent in (base.parent, base / "versions", directory):
                marker = parent / "__init__.py"
                if not marker.exists():
                    atomic_text(marker, "")
            atomic_text(directory / "converter.py", candidate["code"])
            for field in ("mapping", "contract", "cases"):
                write_json(directory / f"{field}.json", candidate[field])
            write_json(directory / "metadata.json", {
                "pair": pair.key, "version": version, "digest": digest(candidate["code"]),
                "approved_by": approval, "approved_at": datetime.now(UTC).isoformat(),
            })
            atomic_text(base / "__init__.py", """from data_translator.runtime import named_converter


def convert(record):
    return named_converter(__name__.rsplit(".", 1)[-1])(record)


def convert_each(data, on_data):
    from data_translator.runtime import dispatch

    return dispatch(named_converter(__name__.rsplit(".", 1)[-1]), data, on_data)
""")
            versions[str(version)] = digest(candidate["code"])
            entry = {"name": name, "active": version, "versions": versions}
            catalog[pair.key] = entry
            write_json(self.path, catalog)
            return entry

    def activate(self, pair, version):
        with lock(self.root, "converters"):
            catalog = self.catalog()
            entry = self.lookup(pair)
            self.load(entry, version)
            entry["active"] = version
            catalog[pair.key] = entry
            write_json(self.path, catalog)

