from data_translator.runtime import named_converter


def convert(record):
    return named_converter(__name__.rsplit(".", 1)[-1])(record)


def convert_each(data, on_data):
    from data_translator.runtime import dispatch

    return dispatch(named_converter(__name__.rsplit(".", 1)[-1]), data, on_data)
