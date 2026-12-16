"""In-memory data conversion with optional converter generation."""

__all__ = ["Translator"]


def __getattr__(name):
    if name == "Translator":
        from .generation import Translator

        return Translator
    raise AttributeError(name)

