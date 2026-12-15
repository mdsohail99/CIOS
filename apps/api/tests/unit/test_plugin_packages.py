"""Sealed plugin packages (spec §17, design §5.1): route agreement,
package isolation, manifest/directory agreement, dynamic mounting.

Each backend section is a package under ``src/plugins/<id>/`` with its
manifest inside it. These tests make "verifiable from the file tree"
a checked property rather than a claim.
"""
from __future__ import annotations

import ast
import importlib
import re
from pathlib import Path

from starlette.routing import WebSocketRoute

from src.core.plugins import get_registry

HERE = Path(__file__).resolve().parent
SRC = HERE.parent.parent / "src"
PLUGINS_DIR = SRC / "plugins"

EXPECTED_IDS = {"dashboard", "jobs", "applications", "resume", "interview",
                "skills", "settings", "activity", "agent", "channels"}
HTTP_METHODS = {"GET", "POST", "PUT", "PATCH", "DELETE"}

# The settings manifest declares two core data-portability routes that
# are served by the core data router (``routers/data.py``, which has no
# manifest — data is a core surface, not a plugin). They are NOT served
# by the settings plugin router, and moving them there would repeat the
# §2.1 V1 mis-attribution in reverse. The agreement test asserts them
# on the core router instead of on the plugin router.
SETTINGS_CORE_DATA_ROUTES = {("/api/v1/data/export", "GET"),
                             ("/api/v1/data/delete", "POST")}


def _manifest_api_routes(manifest) -> set[tuple[str, str]]:
    return {(r.path, m) for r in manifest.routes if r.kind == "api" for m in r.methods}


def _manifest_ws_routes(manifest) -> set[str]:
    return {r.path for r in manifest.routes if r.kind == "ws"}


def _router_api_routes(router) -> set[tuple[str, str]]:
    out = set()
    for route in router.routes:
        methods = {m for m in getattr(route, "methods", set()) or set()} & HTTP_METHODS
        for method in methods:
            out.add((route.path, method))
    return out


def _router_ws_routes(router) -> set[str]:
    return {route.path for route in router.routes if isinstance(route, WebSocketRoute)}


def test_route_agreement_manifest_equals_router():
    """Design §5.1: every manifest's declared API and WS routes equal the
    router's actual routes (normalising path params — both sides use
    ``{param}``). A route in code but missing from the manifest, or
    declared but unimplemented, fails."""
    registry = get_registry()
    assert set(registry.manifests) == EXPECTED_IDS
    for manifest in registry.all():
        module = importlib.import_module(f"src.plugins.{manifest.id}.router")
        declared = _manifest_api_routes(manifest)
        actual = _router_api_routes(module.router)
        if manifest.id == "settings":
            declared = declared - SETTINGS_CORE_DATA_ROUTES
        assert actual == declared, (
            f"{manifest.id}: router routes != manifest routes; "
            f"in code not manifest={sorted(actual - declared)}; "
            f"in manifest not code={sorted(declared - actual)}")
        declared_ws = _manifest_ws_routes(manifest)
        actual_ws = _router_ws_routes(module.router)
        assert actual_ws == declared_ws, (
            f"{manifest.id}: router WS routes != manifest WS routes; "
            f"in code not manifest={sorted(actual_ws - declared_ws)}; "
            f"in manifest not code={sorted(declared_ws - actual_ws)}")


def test_settings_manifest_data_routes_are_served_by_core_data_router():
    """The two data routes the settings manifest declares are served by
    the core data router — assert they exist there, so the exception in
    the agreement test cannot silently hide a dropped route."""
    from src.routers import data as data_router

    actual = _router_api_routes(data_router.router)
    assert SETTINGS_CORE_DATA_ROUTES <= actual


def test_manifest_id_equals_directory_name():
    """Design §1: manifest id == package directory name, for every
    package on disk and in the loaded registry."""
    on_disk = {p.parent.name for p in PLUGINS_DIR.glob("*/manifest.json")}
    assert on_disk == EXPECTED_IDS
    registry = get_registry()
    for manifest in registry.all():
        path = PLUGINS_DIR / manifest.id / "manifest.json"
        assert path.is_file(), f"missing manifest for {manifest.id}"
        assert manifest.id == path.parent.name
    # And no stale manifest copy survives anywhere else.
    assert not (SRC / "core" / "plugin_manifests").exists()


def test_plugin_init_exports_router():
    """Each package's ``__init__`` exports ``router`` (and nothing else
    is required of it)."""
    for pid in sorted(EXPECTED_IDS):
        module = importlib.import_module(f"src.plugins.{pid}")
        assert hasattr(module, "router"), pid
        router_module = importlib.import_module(f"src.plugins.{pid}.router")
        assert module.router is router_module.router


def _app_mounted_routes(app) -> set[tuple[str, str]]:
    """(path, method) pairs the app actually serves.

    FastAPI >= 0.165 mounts routers lazily: ``app.routes`` holds
    ``_IncludedRouter`` placeholders whose routes only materialise at
    request time, so iterating ``app.routes`` directly sees no plugin
    routes. ``fastapi.routing.iter_route_contexts`` expands the
    placeholders to the effective routes (same resolution the request
    router uses), which is what this test needs to assert."""
    from fastapi.routing import iter_route_contexts

    out = set()
    for ctx in iter_route_contexts(app.routes):
        methods = {m for m in (ctx.methods or set())} & HTTP_METHODS
        for method in methods:
            out.add((ctx.path, method))
    return out


def _app_mounted_ws_routes(app) -> set[str]:
    from fastapi.routing import iter_route_contexts

    return {
        ctx.path
        for ctx in iter_route_contexts(app.routes)
        if isinstance(getattr(ctx, "route", None), WebSocketRoute)
    }


def test_dynamic_mounting_serves_every_manifest_route():
    """Design §5.1: plugin routers are mounted from the registry, so
    every manifest API route is reachable on the app (plus the core
    routers' routes)."""
    from src.main import app

    mounted = _app_mounted_routes(app)
    mounted_ws = _app_mounted_ws_routes(app)
    registry = get_registry()
    for manifest in registry.all():
        for path, method in _manifest_api_routes(manifest):
            assert (path, method) in mounted, f"{manifest.id}: {method} {path} not mounted"
        for path in _manifest_ws_routes(manifest):
            assert path in mounted_ws, f"{manifest.id}: WS {path} not mounted"
    # Core routers stay explicit and mounted too.
    assert ("/auth/login", "POST") in mounted
    assert ("/api/v1/email/status", "GET") in mounted
    assert ("/api/v1/data/export", "GET") in mounted


def _resolve_relative(package: str, level: int, module: str | None) -> str:
    """Resolve a relative import (level dots) from ``package`` to an
    absolute dotted name. ``level=1`` is the package itself."""
    parts = package.split(".")
    if level > len(parts):
        return ""
    base = parts[:len(parts) - level + 1]
    if module:
        base = base + module.split(".")
    return ".".join(base)


def test_no_cross_plugin_import():
    """Plugin isolation, extended to ``plugins.*``: no plugin module may
    import another plugin's code — routers, services, or runner.
    Imports of core (``src.core.*``, ``src.models``, ``src.schemas``,
    ``src.serializers``, ``src.services.*`` — the core-owned services)
    are allowed, as are imports within the same plugin.

    Documented exception: ``plugins/agent/runner.py`` is the agent
    orchestrator and drives the live job search and resume tailoring
    through the jobs/resume plugin services (``job_search``,
    ``tailoring``) — the design's §3.3 move left no core home for
    those calls. Accepted by the coordinator 2026-12-01 as the
    agent-as-orchestrator exception (ADR-025); it is allowlisted here
    by exact module, not by pattern.
    No other cross-plugin import is allowed, and the runner may not
    import another plugin's *router*."""
    allowed_runner_imports = {
        "src.plugins.jobs.services.job_search",
        "src.plugins.resume.services.tailoring",
    }
    offenders = []
    for path in sorted(PLUGINS_DIR.rglob("*.py")):
        rel = path.relative_to(SRC).as_posix()  # plugins/<id>/...
        parts = rel.split("/")
        own_id = parts[1]
        package = ".".join(["src"] + parts[1:-1])  # e.g. src.plugins.jobs.services
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            targets: list[str] = []
            if isinstance(node, ast.ImportFrom):
                if node.level and node.level > 0:
                    targets.append(_resolve_relative(package, node.level, node.module))
                elif node.module:
                    targets.append(node.module)
            elif isinstance(node, ast.Import):
                targets.extend(a.name for a in node.names)
            for target in targets:
                m = re.match(r"src\.plugins\.([a-z][a-z0-9-]*)", target)
                if not m or m.group(1) == own_id:
                    continue
                if (str(path.relative_to(SRC)) == "plugins/agent/runner.py"
                        and target in allowed_runner_imports):
                    continue
                offenders.append(f"{rel}: imports {target}")
    assert offenders == []


def test_no_core_router_or_service_imports_plugin():
    """Layering (design §2.2): core, routers and services must never
    import plugin code — plugins talk to core, never the reverse.
    Scans ``src/core/``, ``src/routers/`` and ``src/services/`` (plus
    ``src/main.py``) for static imports resolving to ``src.plugins.*``.

    Documented allowlist — ``main.py`` ONLY:
    - the jobs digest scheduler import (``.plugins.jobs.services.
      digest``), explicitly allowed by design §5.1;
    - the registry-driven mounting (``importlib.import_module`` in
      ``main.py``) is a dynamic string load, not a static import, so
      this AST scan does not see it.
    Everything else is an offender, including the former
    ``core/apply.py`` inline ``from ..plugins.agent import
    browser_store`` (re-audit item 8): the session close now lives
    behind the Event Bus in ``plugins/agent/subscribers.py``.

    The registry's own dynamic loads — ``core/plugins.py``
    ``router_module()`` and ``core/subscribers.py`` auto-discovery —
    are also string-based ``importlib`` loads keyed by manifest id,
    never a static import of a named plugin; they are the mechanism,
    not a violation, and this scan does not flag them."""
    allowed_main_imports = {"src.plugins.jobs.services.digest"}
    offenders = []
    roots = [SRC / "core", SRC / "routers", SRC / "services", SRC / "main.py"]
    for root in roots:
        paths = [root] if root.is_file() else sorted(root.rglob("*.py"))
        for path in paths:
            rel = path.relative_to(SRC).as_posix()
            parts = rel.split("/")
            package = "src" if len(parts) == 1 else ".".join(["src"] + parts[:-1])
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                targets: list[str] = []
                if isinstance(node, ast.ImportFrom):
                    if node.level and node.level > 0:
                        targets.append(_resolve_relative(package, node.level, node.module))
                    elif node.module:
                        targets.append(node.module)
                elif isinstance(node, ast.Import):
                    targets.extend(a.name for a in node.names)
                for target in targets:
                    if not re.match(r"src\.plugins\.[a-z][a-z0-9-]*", target):
                        continue
                    if path == SRC / "main.py" and target in allowed_main_imports:
                        continue
                    offenders.append(f"{rel}: imports {target}")
    assert offenders == []


def test_no_plugin_imports_a_router():
    """No plugin module may import any router module (plugin or core):
    routers are entry points, not libraries. ``main.py`` is the only
    module that wires routers together."""
    offenders = []
    for path in sorted(PLUGINS_DIR.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if ".router import" in text or "routers." in text or ".router" in text:
            # The package __init__ re-exports its OWN router — allowed.
            if path.name == "__init__.py" and "from .router import router" in text:
                continue
            offenders.append(str(path.relative_to(SRC)))
    assert offenders == []


def test_services_dir_contains_only_core_owned_services():
    """After wave 2, ``src/services/`` holds only core-owned services
    (design §3.3): matching, the email scheduler, the Gmail sync
    service, and the calendar service (interview invites from Gmail
    -> calendar, the Gmail sync's counterpart — core, not a plugin).
    A plugin service living there is a packaging failure."""
    remaining = {p.name for p in (SRC / "services").glob("*.py")}
    assert remaining == {"__init__.py", "matching.py", "email_scheduler.py", "gmail_sync.py",
                         "calendar.py"}


def test_old_locations_are_gone():
    """The move leaves no stale copy behind: no top-level apply module,
    no src/agent package, no moved router/service file, no manifest
    directory."""
    gone = [SRC / "apply.py", SRC / "agent", SRC / "core" / "plugin_manifests"]
    gone += [SRC / "routers" / f"{name}.py" for name in
             ("jobs", "digest", "applications", "resumes", "skills", "learning",
              "voice", "agent", "audit")]
    gone += [SRC / "services" / f"{name}.py" for name in
             ("job_search", "salary", "scam", "digest", "follow_up", "tailoring",
              "learning", "voice")]
    gone.append(SRC / "plugins" / "jobs" / "services" / "scam.py")
    missing = [str(p.relative_to(SRC)) for p in gone if p.exists()]
    assert missing == [], f"stale locations still exist: {missing}"
