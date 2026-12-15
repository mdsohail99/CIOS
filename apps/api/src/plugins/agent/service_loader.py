"""Load the standalone service modules (agent-worker, browser-worker)
into the API process for the local-first monolith.

The services stay standalone-importable (they have no FastAPI
dependency); the API loads them by file path so the agent runner can
drive the real browser worker and the real LangGraph agent in-process.
The agent-worker is loaded as a package so its relative imports
(``graph`` importing ``tools``) keep working. No other service code is
imported this way.
"""
from __future__ import annotations

import importlib
import importlib.machinery
import importlib.util
import sys

from ...core.paths import repo_root

_REPO_ROOT = repo_root()


def load_service_module(name: str, relative_path: str):
    """Load ``cios/<relative_path>`` as a top-level module ``name``.
    Returns the cached module on repeat calls."""
    if name in sys.modules:
        return sys.modules[name]
    path = _REPO_ROOT / relative_path
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot load service module {name} from {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def load_agent_worker():
    """Return (graph_module, tools_module) from services/agent-worker,
    loaded as the ``cios_agent_worker`` package."""
    package_name = "cios_agent_worker"
    if package_name not in sys.modules:
        spec = importlib.machinery.ModuleSpec(package_name, loader=None, is_package=True)
        spec.submodule_search_locations = [str(_REPO_ROOT / "services" / "agent-worker" / "src")]
        package = importlib.util.module_from_spec(spec)
        sys.modules[package_name] = package
    graph = importlib.import_module(f"{package_name}.graph")
    tools = importlib.import_module(f"{package_name}.tools")
    return graph, tools


def load_browser_worker():
    """Return the browser-worker module from services/browser-worker."""
    return load_service_module("cios_browser_worker", "services/browser-worker/src/worker.py")
