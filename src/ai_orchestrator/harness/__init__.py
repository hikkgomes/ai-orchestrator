"""Persistent, project-independent coordination of subscription-backed coding clients."""

__all__ = ["Controller"]


def __getattr__(name: str):
    if name == "Controller":
        from .controller import Controller

        return Controller
    raise AttributeError(name)
