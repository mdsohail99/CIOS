"""PluginRegistry — auto-discovery of job-source plugins.

Discovery uses pkgutil over ``cios_search.plugins.<name>.plugin``: adding a source
is 1 file + 0 orchestrator edits. A plugin is active only when its
class ENABLED flag is True AND config/plugins.yaml enables it AND its
semver satisfies the configured minimum.
"""
from __future__ import annotations

import importlib
import pkgutil
from pathlib import Path

import yaml
from packaging.version import Version

from .base import JobSourcePlugin

CONFIG_DIR = Path(__file__).resolve().parents[3] / "config"  # services/search/config


def load_plugins_config(path: Path | str | None = None) -> dict:
    path = Path(path) if path else CONFIG_DIR / "plugins.yaml"
    if not path.exists():
        return {}
    return yaml.safe_load(path.read_text()) or {}


def load_regions_config(path: Path | str | None = None) -> dict:
    path = Path(path) if path else CONFIG_DIR / "plugins_regions.yaml"
    if not path.exists():
        return {"regions": {}}
    return yaml.safe_load(path.read_text()) or {"regions": {}}


class PluginRegistry:
    """Discovers, validates and serves the plugin set."""

    def __init__(self, package: str = "cios_search.plugins",
                 config_path: Path | str | None = None,
                 regions_path: Path | str | None = None) -> None:
        self.package_name = package
        self.config = load_plugins_config(config_path)
        self.regions = load_regions_config(regions_path).get("regions", {})
        self._plugins: dict[str, JobSourcePlugin] = {}
        self.errors: dict[str, str] = {}

    def discover(self) -> dict[str, JobSourcePlugin]:
        """Import every <package>.<name>.plugin module and instantiate it."""
        try:
            package = importlib.import_module(self.package_name)
        except ImportError as exc:
            self.errors["__package__"] = str(exc)
            return {}
        for mod in pkgutil.iter_modules(package.__path__):
            if mod.name.startswith("_") or mod.name == "sdk":
                continue
            self._load_one(mod.name)
        return dict(self._plugins)

    def _load_one(self, name: str) -> None:
        # A directory with no plugin.py yet (e.g. a pack still being
        # built) is not an error — skip it silently.
        import importlib.util
        if importlib.util.find_spec(f"{self.package_name}.{name}.plugin") is None:
            return
        try:
            module = importlib.import_module(f"{self.package_name}.{name}.plugin")
            cls = module.PLUGIN
            plugin = cls()
        except Exception as exc:  # noqa: BLE001 — a broken plugin must not kill discovery
            self.errors[name] = f"{type(exc).__name__}: {exc}"
            return
        if not isinstance(plugin, JobSourcePlugin):
            self.errors[name] = "PLUGIN is not a JobSourcePlugin"
            return
        cfg = (self.config.get("plugins", {}) or {}).get(plugin.NAME, {})
        if cfg.get("enabled", True) is False:
            return  # disabled in config: not active, not an error
        if not plugin.ENABLED:
            return  # disabled in code: not active, not an error
        min_version = cfg.get("min_version")
        if min_version:
            try:
                if Version(plugin.VERSION) < Version(str(min_version)):
                    self.errors[name] = (
                        f"version {plugin.VERSION} < required {min_version}")
                    return
            except (ValueError, AttributeError, TypeError) as exc:  # bad/missing VERSION
                self.errors[name] = f"bad version: {exc}"
                return
        self._plugins[plugin.NAME] = plugin

    def all(self) -> dict[str, JobSourcePlugin]:
        if not self._plugins and not self.errors:
            self.discover()
        return dict(self._plugins)

    def for_region(self, region: str) -> dict[str, JobSourcePlugin]:
        """Global plugins + plugins mapped to ``region``."""
        names = set(self.regions.get("global", []))
        names.update(self.regions.get(region, []))
        return {n: p for n, p in self.all().items() if n in names}

    def get(self, name: str) -> JobSourcePlugin | None:
        return self.all().get(name)
