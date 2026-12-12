"""Load the pure modules of the integration by path, as the fuzz harness does.

collector.py and habits.py import nothing from Home Assistant nor from the
package: loading them alone proves it.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
from types import ModuleType

_PACKAGE = Path(__file__).resolve().parent.parent / "custom_components" / "idf_mobilite"


def load(name: str) -> ModuleType:
    """Load a module of the integration by path, once."""
    key = f"idf_pure_{name}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, _PACKAGE / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module
