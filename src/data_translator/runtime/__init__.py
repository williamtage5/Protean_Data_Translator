from collections.abc import Mapping

from ..errors import ConversionError, ConverterNotFoundError
from ..registry import Pair, Registry

__all__ = ["ConversionError", "ConverterNotFoundError", "get_converter", "translate"]


def named_converter(name):
    return Registry().by_name(name)


def get_converter(input_format, output_format, *, rule="default", version=None, root=None):
    registry = Registry(root)
    return registry.load(registry.lookup(Pair(input_format, output_format, rule)), version)


def dispatch(converter, data, on_data):
    if not callable(on_data):
        raise TypeError("on_data must be callable")
    if isinstance(data, (str, bytes, bytearray)):
        raise TypeError("Pass a mapping or an iterable of mappings")
    records = (data,) if isinstance(data, Mapping) else data
    count = 0
    for index, record in enumerate(records):
        try:
            if not isinstance(record, Mapping):
                raise TypeError("Expected a mapping")
            result = converter(record)
            if result is None:
                continue
            if isinstance(result, Mapping):
                emitted = (result,)
            elif isinstance(result, list) and all(isinstance(item, Mapping) for item in result):
                emitted = result
            else:
                raise TypeError("Expected the converter to return a mapping, list of mappings, or None")
        except Exception as exc:
            raise ConversionError(index, type(exc).__name__) from None
        for item in emitted:
            on_data(item)
            count += 1
    return count


def translate(input_format, output_format, data, *, on_data, rule="default", version=None,
              root=None):
    converter = get_converter(input_format, output_format, rule=rule, version=version, root=root)
    return dispatch(converter, data, on_data)

