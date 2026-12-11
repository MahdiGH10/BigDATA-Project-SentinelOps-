"""Load the worker's standard-library-only modules by path, so web tests can check the contract between the two sides:
what the worker WRITES (heartbeats, notification rows) is exactly what the web app READS."""
import importlib.util
import sys
from pathlib import Path

import pytest

WORKER = Path(__file__).resolve().parents[2] / "worker"


def load(name: str):
    path = WORKER / f"{name}.py"
    if not path.is_file():
        pytest.skip("the worker directory is not mounted")
    key = f"_worker_{name}"
    if key in sys.modules:
        return sys.modules[key]
    spec = importlib.util.spec_from_file_location(key, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[key] = module
    spec.loader.exec_module(module)
    return module
