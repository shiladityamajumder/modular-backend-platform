"""Finds the modules. Every folder in `app/modules` is one, so there is no list to maintain."""

import importlib
import importlib.util
import pkgutil
from types import ModuleType

import app.modules


def import_all(file: str) -> list[ModuleType]:
    """Import this file, such as `api` or `models`, from every module that has it."""
    names = [m.name for m in pkgutil.iter_modules(app.modules.__path__, "app.modules.")]
    return [
        importlib.import_module(f"{name}.{file}")
        for name in names
        if importlib.util.find_spec(f"{name}.{file}")
    ]
