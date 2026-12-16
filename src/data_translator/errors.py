class TranslatorError(Exception):
    """Base error for the public API."""


class ConverterNotFoundError(TranslatorError):
    """No published converter matches the requested pair."""


class ConversionError(TranslatorError):
    def __init__(self, index, error_type):
        self.index = index
        super().__init__(f"Conversion failed at record {index} ({error_type}).")


class ValidationError(TranslatorError):
    """An asset or proposed conversion failed validation."""

