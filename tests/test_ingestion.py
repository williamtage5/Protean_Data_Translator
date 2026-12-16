import json

import pytest

from data_translator.errors import ValidationError
from data_translator.ingestion import ExampleLibrary


def batch(root, name, files):
    folder = root / "inbox" / "pending" / name
    (folder / "materials").mkdir(parents=True)
    (folder / "需求.md").write_text("整理本批次样例", encoding="utf-8")
    for filename, content in files.items():
        (folder / "materials" / filename).write_text(content, encoding="utf-8")
    return folder


def test_mixed_batch_stops_before_fetch_or_publication(tmp_path):
    library = ExampleLibrary(tmp_path)
    batch(tmp_path, "one", {"first.json": '{"a":1,"b":2}'})
    plan = {"formats": [{"id": "test.data@1", "samples": ["materials/first.json"]}]}
    assert library.publish_batch("one", plan)["archived"]
    original = library.catalog()
    pending = batch(tmp_path, "two", {
        "renamed.json": '{\n "b": 2, "a": 1 \n}',
        "new.json": '{"a":2,"b":3}',
        "fetch.py": 'raise AssertionError("This script must not run")',
    })
    plan = {"require_fetch": True, "formats": [{
        "id": "test.other@1", "samples": ["materials/new.json"],
        "fetch": {"path": "materials/fetch.py"},
    }]}
    result = library.publish_batch("two", plan, verify_fetch=True)
    assert result["status"] == "duplicate"
    assert result["matches"][0]["format"] == "test.data@1"
    assert result["matches"][0]["submitted"].endswith("renamed.json")
    assert pending.exists()
    assert library.catalog() == original
    batch(tmp_path, "three", {"new.json": '{"a":2,"b":3}'})
    result = library.publish_batch("three", {"formats": [
        {"id": "test.data@1", "samples": ["materials/new.json"]}
    ]})
    assert result["status"] == "published"
    assert len(library.catalog()["test.data@1"]["samples"]) == 2


def test_explicit_supplement_reuses_the_existing_data(tmp_path):
    library = ExampleLibrary(tmp_path)
    batch(tmp_path, "one", {"sample.json": '{"a":1}'})
    library.publish_batch("one", {"formats": [
        {"id": "test.data@1", "samples": ["materials/sample.json"]}
    ]})
    original = library.catalog()["test.data@1"]["samples"]
    batch(tmp_path, "two", {"again.json": '{"a":1}'})
    result = library.publish_batch("two", {"supplement_existing": "test.data@1", "formats": [
        {"id": "test.data@1", "description": "More context", "samples": ["materials/again.json"]}
    ]})
    assert result["status"] == "published"
    assert library.catalog()["test.data@1"]["samples"] == original


def test_required_real_call_allows_codes_only_and_keeps_failed_batch_pending(tmp_path):
    library = ExampleLibrary(tmp_path)
    pending = batch(tmp_path, "live", {
        "fetch.py": "def fetch_data(limit):\n    return [{'id': i} for i in range(limit)]\n"
    })
    plan = {"require_fetch": True, "formats": [
        {"id": "test.live@1", "fetch": {"path": "materials/fetch.py", "parameters": {"limit": 1}}}
    ]}
    with pytest.raises(ValidationError, match="verification is still required"):
        library.publish_batch("live", plan)
    assert pending.exists()
    plan["formats"][0]["fetch"]["parameters"]["limit"] = 0
    with pytest.raises(ValidationError, match="Take-sample call failed"):
        library.publish_batch("live", plan, verify_fetch=True)
    assert library.catalog() == {}
    plan["formats"][0]["fetch"]["parameters"]["limit"] = 1
    assert library.publish_batch("live", plan, verify_fetch=True)["archived"]
    assert library.model_samples("test.live@1") == [{"id": 0}]
    assert library.sample_live("test.live@1", 1) == [{"id": 0}]


def test_partial_overlap_requires_an_explicit_decision(tmp_path):
    library = ExampleLibrary(tmp_path)
    batch(tmp_path, "one", {"sample.json": '[{"a":1},{"a":2}]'})
    library.publish_batch("one", {"formats": [
        {"id": "test.data@1", "samples": ["materials/sample.json"]}
    ]})
    pending = batch(tmp_path, "two", {"partly_new.json": '[{"a":2},{"a":3}]'})
    plan = {"formats": [{"id": "test.data@1", "samples": ["materials/partly_new.json"]}]}
    assert library.publish_batch("two", plan)["status"] == "needs_review"
    assert pending.exists()
    assert library.publish_batch("two", dict(plan, allow_record_overlap=True))["archived"]


def test_two_format_batch_is_not_partially_published(tmp_path):
    library = ExampleLibrary(tmp_path)
    batch(tmp_path, "multi", {"sample.json": json.dumps({"a": 1})})
    with pytest.raises(ValidationError, match="At least one data sample"):
        library.publish_batch("multi", {"formats": [
            {"id": "test.a@1", "samples": ["materials/sample.json"]},
            {"id": "test.b@1"},
        ]})
    assert library.catalog() == {}
    assert not (tmp_path / "examples").exists()
