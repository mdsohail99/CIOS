"""Subscriber registration (spec §18, design §6.3).

Import each plugin's ``subscribers`` module (if present) and call its
``register()``. Convention: ``src.plugins.<id>.subscribers:register``.
A plugin without the module subscribes to nothing — that is fine.
Called once from ``main.startup()``, after ``get_registry()``.

Registration is import-time side-effect-free: importing a
``subscribers`` module must not subscribe anything; only calling
``register()`` does.
"""
from __future__ import annotations

import importlib
import importlib.util


def register_all_subscribers(registry) -> None:
    """Register every plugin's subscribers from the registry."""
    for manifest in registry.all():
        module_name = f"src.plugins.{manifest.id}.subscribers"
        try:
            spec = importlib.util.find_spec(module_name)
        except (ModuleNotFoundError, ImportError):
            # Parent package (or the module) does not exist yet — the
            # plugin subscribes to nothing.
            continue
        if spec is None:
            continue
        module = importlib.import_module(module_name)
        register = getattr(module, "register", None)
        if register is not None:
            register()
