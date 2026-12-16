import os
import subprocess
import sys
from pathlib import Path

import pytest

from converters.person_flat_to_nested import convert, convert_each
from data_translator import Translator
from data_translator.runtime import ConversionError, ConverterNotFoundError, translate

SOURCE = "demo.person.flat@1"
TARGET = "demo.person.nested@1"
RECORD = {"person_id": "42", "name": "Lin", "postal_code": "00123"}
EXPECTED = {"id": 42, "profile": {"name": "Lin", "postal_code": "00123"}}


def test_direct_and_ordered_callbacks_use_the_same_code():
    assert convert(RECORD) == EXPECTED
    assert RECORD["person_id"] == "42"
    outputs = []
    assert translate(SOURCE, TARGET, (dict(RECORD, person_id=str(i)) for i in range(3)),
                     on_data=outputs.append) == 3
    assert [row["id"] for row in outputs] == [0, 1, 2]
    assert convert_each(RECORD, outputs.append) == 1
    assert outputs[-1] == EXPECTED


def test_reuses_converter_without_model():
    class Offline:
        def propose(self, *_):
            pytest.fail("Published conversion attempted model generation")

    outputs = []
    assert Translator(provider=Offline()).translate(SOURCE, TARGET, RECORD,
                                                   on_data=outputs.append) == 1
    assert outputs == [EXPECTED]


def test_fresh_process_requires_no_generation_imports():
    project = Path(__file__).resolve().parents[1]
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(map(str, (project / "src", project))))
    command = [
        sys.executable, "-B", "-c",
        "import sys; from data_translator.runtime import translate; "
        "from converters.person_flat_to_nested import convert; "
        f"record={RECORD!r}; output=[]; "
        f"translate({SOURCE!r}, {TARGET!r}, record, on_data=output.append); "
        "assert output == [convert(record)]; "
        "assert 'data_translator.generation' not in sys.modules",
    ]
    assert subprocess.run(command, cwd=project, env=env, capture_output=True).returncode == 0


def test_missing_and_failed_records_and_callback_behavior():
    outputs = []
    with pytest.raises(ConverterNotFoundError):
        translate(TARGET, SOURCE, RECORD, on_data=outputs.append)
    with pytest.raises(ConversionError, match="record 1") as error:
        translate(SOURCE, TARGET, [RECORD, dict(RECORD, person_id="private"), RECORD],
                  on_data=outputs.append)
    assert "private" not in str(error.value)
    assert outputs == [EXPECTED]

    def erroring_callback(result):
        raise RuntimeError("consumer stopped")

    with pytest.raises(RuntimeError, match="consumer stopped"):
        translate(SOURCE, TARGET, RECORD, on_data=erroring_callback)
