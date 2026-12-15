"""Inbound MCP server (JSON-RPC 2.0) exposing full CIOS workspace control.

Speaks the MCP wire protocol (``2025-03-26`` / ``2024-11-05``) over JSON-RPC 2.0
without requiring the external ``mcp`` SDK (which conflicts with FastAPI's
pinned Pydantic/Starlette versions). Reuses ``AgentToolContext`` and
``TOOL_SCHEMAS`` directly so external harnesses (Claude Desktop, Cursor,
Antigravity, Codex) get the exact same server-side tools, DB persistence,
audit trail, and ADR-026/028 safety gates as the built-in assistant.
"""
from __future__ import annotations

import json
import uuid
from typing import Any

import structlog
from fastapi import HTTPException
from sqlalchemy.orm import Session

from ..core.audit import write_audit
from ..core.redaction import redact_text
from ..core.security import get_user_settings
from ..models.models import Application, Resume
from .transport import MCP_PROTOCOL_VERSION

log = structlog.get_logger("cios-mcp")

SUPPORTED_PROTOCOL_VERSIONS = ("2025-03-26", "2024-11-05")
SERVER_INFO = {"name": "cios", "version": "1.0.0"}

_READ_ONLY_TOOLS = frozenset({
    "search_jobs",
    "get_applications",
    "get_skills_gap",
    "get_interview_prep",
    "query_qa_memory",
    "query_playbook",
    "recruiter_review",
    "check_posting",
    "get_job",
    "list_profiles",
    "get_profile_gaps",
    "list_contacts",
    "get_dashboard_summary",
    "list_resumes",
    "get_resume",
    "get_system_health",
    "get_email_status",
    "list_email_updates",
    "list_calendar_events",
    "get_channels_status",
    "get_mobile_access_status",
    "get_salary_insight",
    "compare_offers",
})

_OPEN_WORLD_TOOLS = frozenset({
    "discover_jobs",
    "browser_open_job",
    "delegate_browser_task",
    "sync_emails",
    "test_telegram_channel",
    "poll_telegram_channel",
    "whatsapp_pairing",
    "propose_channel_approval",
    "manage_mobile_access",
    "browser_control",
})

_EXTRA_TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "name": "discover_jobs",
        "description": "Trigger live multi-source job discovery and ingestion into the local CIOS database.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Job title or keyword query (defaults to active profile)."},
                "location": {"type": "string", "description": "Optional city/region filter."},
                "remoteOnly": {"type": "boolean", "description": "Restrict discovery to remote roles."},
                "dryRun": {"type": "boolean", "description": "Preview discovery counts without writing DB rows."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "list_resumes",
        "description": "List the user's Master and tailored resumes with ATS scores and approval status.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "get_resume",
        "description": "Fetch full structured JSON and scoring details for a resume (defaults to active Master Resume).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "resume_id": {"type": "string", "description": "Optional resume UUID."},
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "submit_application",
        "description": (
            "Mark a prepared application as submitted (requires explicit confirm=true; "
            "enforces server-side submission and Trash guards)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "application_id": {"type": "string", "description": "Prepared application UUID."},
                "confirm": {
                    "type": "boolean",
                    "description": "Must be true to confirm explicit user approval to submit.",
                },
            },
            "required": ["application_id", "confirm"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_system_health",
        "description": "Return live CIOS system status, active profile summary, and workspace settings.",
        "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
    },
    {
        "name": "agent_chat",
        "description": "Send a natural-language instruction to the built-in CIOS assistant and return its reply and cards.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "message": {"type": "string", "description": "Instruction or question for the CIOS assistant."},
                "thread_id": {"type": "string", "description": "Optional existing conversation thread UUID."},
            },
            "required": ["message"],
            "additionalProperties": False,
        },
    },
]

_RESOURCES: list[dict[str, str]] = [
    {
        "uri": "cios://dashboard",
        "name": "CIOS Dashboard Summary",
        "description": "Live counts of jobs, tracked applications by status, profile completeness, and pending follow-ups.",
        "mimeType": "application/json",
    },
    {
        "uri": "cios://profiles",
        "name": "CIOS Career Profiles",
        "description": "All career profiles with active selection, target roles, and completeness.",
        "mimeType": "application/json",
    },
    {
        "uri": "cios://applications",
        "name": "CIOS Tracked Applications",
        "description": "Recent tracked job applications and current pipeline statuses.",
        "mimeType": "application/json",
    },
    {
        "uri": "cios://resumes",
        "name": "CIOS Resumes",
        "description": "Master and tailored resumes with ATS scores and versions.",
        "mimeType": "application/json",
    },
]

_RESOURCE_TEMPLATES: list[dict[str, str]] = [
    {
        "uriTemplate": "cios://job/{job_id}",
        "name": "CIOS Job Details",
        "description": "Full job listing details, match signals, and description for a specific job UUID.",
        "mimeType": "application/json",
    },
    {
        "uriTemplate": "cios://resume/{resume_id}",
        "name": "CIOS Resume Details",
        "description": "Structured JSON content, ATS score, and grounding report for a specific resume UUID.",
        "mimeType": "application/json",
    },
]

_PROMPTS: list[dict[str, Any]] = [
    {
        "name": "job-hunt-brief",
        "description": "Discover and rank top matching roles for the active CIOS profile with legitimacy checks.",
        "arguments": [
            {"name": "query", "description": "Optional job title or keywords (defaults to active profile).", "required": False},
            {"name": "location", "description": "Optional target city, country, or 'Remote'.", "required": False},
        ],
    },
    {
        "name": "tailor-and-check",
        "description": "Tailor a grounded resume and cover letter for a target job and verify ATS alignment.",
        "arguments": [
            {"name": "job_id", "description": "Target job UUID from search_jobs.", "required": True},
        ],
    },
    {
        "name": "interview-prep-session",
        "description": "Prepare interview talking points, likely questions, and skill-gap notes for a role.",
        "arguments": [
            {"name": "job_id", "description": "Optional target job UUID.", "required": False},
        ],
    },
    {
        "name": "weekly-pipeline-review",
        "description": "Review tracked applications, dashboard metrics, and draft follow-ups without sending.",
        "arguments": [],
    },
]


def _annotations_for(name: str) -> dict[str, bool]:
    is_read_only = name in _READ_ONLY_TOOLS
    return {
        "readOnlyHint": is_read_only,
        "destructiveHint": name == "submit_application",
        "idempotentHint": is_read_only,
        "openWorldHint": name in _OPEN_WORLD_TOOLS,
    }


def _agent_tools_catalog() -> list[dict[str, Any]]:
    """Load the 32 core agent tools as MCP tool definitions."""
    from ..plugins.agent.runner import load_agent_worker

    _graph_mod, tools_mod = load_agent_worker()
    catalog: list[dict[str, Any]] = []
    for entry in getattr(tools_mod, "TOOL_SCHEMAS", ()):
        fn = entry.get("function") if isinstance(entry, dict) else None
        if not isinstance(fn, dict) or not fn.get("name"):
            continue
        name = fn["name"]
        catalog.append(
            {
                "name": name,
                "description": fn.get("description") or "",
                "inputSchema": fn.get("parameters") or {"type": "object", "properties": {}},
                "annotations": _annotations_for(name),
            }
        )
    return catalog


def list_mcp_tools() -> list[dict[str, Any]]:
    """Return every CIOS MCP tool definition (32 core agent tools + workspace tools)."""
    seen: set[str] = set()
    tools: list[dict[str, Any]] = []
    for item in [*_agent_tools_catalog(), *_EXTRA_TOOL_SCHEMAS]:
        name = item["name"]
        if name not in seen:
            seen.add(name)
            enriched = dict(item)
            enriched.setdefault("annotations", _annotations_for(name))
            tools.append(enriched)
    return tools


_OWNER_ONLY_TOOLS = frozenset({
    "manage_mobile_access",
    "create_mobile_pair_token",
})
_TOOL_PLUGIN_MAP: dict[str, str] = {
    "discover_jobs": "jobs",
    "search_jobs": "jobs",
    "get_job": "jobs",
    "check_posting": "jobs",
    "save_job": "jobs",
    "get_applications": "applications",
    "apply_to_job": "applications",
    "update_application_status": "applications",
    "submit_application": "applications",
    "draft_followup": "applications",
    "list_contacts": "applications",
    "create_contact": "applications",
    "manage_contacts": "applications",
    "list_resumes": "resume",
    "get_resume": "resume",
    "tailor_resume": "resume",
    "tailor_cover_letter": "resume",
    "tailor_patch_bullet": "resume",
    "recruiter_review": "resume",
    "get_skills_gap": "skills",
    "get_salary_insight": "skills",
    "get_interview_prep": "interview",
    "compare_offers": "interview",
    "agent_chat": "agent",
    "browser_open_job": "agent",
    "delegate_browser_task": "agent",
    "browser_control": "agent",
    "remember_qa_memory": "agent",
    "query_qa_memory": "agent",
    "query_playbook": "agent",
    "playbook_record_lesson": "agent",
    "get_channels_status": "channels",
    "test_telegram_channel": "channels",
    "poll_telegram_channel": "channels",
    "whatsapp_pairing": "channels",
    "propose_channel_approval": "channels",
}


def _check_mcp_tool_access(db: Session, user: Any, name: str, role: str | None) -> None:
    if name in _OWNER_ONLY_TOOLS and (role or "user") != "owner":
        raise HTTPException(status_code=403, detail="Insufficient role for host-wide Mobile Access control")
    plugin_id = _TOOL_PLUGIN_MAP.get(name)
    if not plugin_id:
        return
    try:
        from ..core.plugins import PluginPermissionError, get_registry

        manifest = get_registry().get(plugin_id)
        if manifest.toggleable:
            get_registry().require_enabled(db, str(user.id), plugin_id)
    except HTTPException:
        raise
    except PluginPermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from None


def _validate_tool_arguments(schema: dict[str, Any], args: dict[str, Any]) -> str | None:
    """Validate required fields, primitive types, enums, and unexpected keys against ``inputSchema``."""
    required = schema.get("required") or []
    missing = [
        key for key in required
        if key not in args or args[key] is None or (isinstance(args[key], str) and not args[key].strip())
    ]
    if missing:
        return f"Invalid arguments: missing required field(s): {', '.join(missing)}"
    props = schema.get("properties") or {}
    if schema.get("additionalProperties") is False:
        allowed = set(props.keys())
        extra = sorted(k for k in args if k not in allowed)
        if extra:
            return f"Invalid arguments: unexpected parameter(s): {', '.join(extra)}"
    for key, val in args.items():
        if val is None or key not in props or not isinstance(props[key], dict):
            continue
        spec = props[key]
        expected = spec.get("type")
        if expected == "string":
            if not isinstance(val, str):
                return f"Invalid arguments: '{key}' must be a string"
            if isinstance(spec.get("maxLength"), int) and len(val) > spec["maxLength"]:
                return f"Invalid arguments: '{key}' exceeds maximum length"
        elif expected == "boolean":
            if not isinstance(val, bool):
                return f"Invalid arguments: '{key}' must be a boolean"
        elif expected == "integer":
            if isinstance(val, bool) or not isinstance(val, int):
                return f"Invalid arguments: '{key}' must be an integer"
        elif expected == "number":
            if isinstance(val, bool) or not isinstance(val, (int, float)):
                return f"Invalid arguments: '{key}' must be a number"
        elif expected == "array":
            if not isinstance(val, list):
                return f"Invalid arguments: '{key}' must be an array"
        elif expected == "object" and not isinstance(val, dict):
            return f"Invalid arguments: '{key}' must be an object"
        if isinstance(spec.get("minimum"), (int, float)) and isinstance(val, (int, float)) and val < spec["minimum"]:
            return f"Invalid arguments: '{key}' below minimum ({spec['minimum']})"
        if isinstance(spec.get("maximum"), (int, float)) and isinstance(val, (int, float)) and val > spec["maximum"]:
            return f"Invalid arguments: '{key}' above maximum ({spec['maximum']})"
        enum_vals = spec.get("enum")
        if isinstance(enum_vals, list) and val not in enum_vals:
            return f"Invalid arguments: '{key}' must be one of {', '.join(map(str, enum_vals))}"
    return None


def _execute_extra_tool(db: Session, user: Any, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if name == "discover_jobs":
        from ..plugins.jobs.router import DiscoverJobsIn, discover_jobs

        body = DiscoverJobsIn(
            query=arguments.get("query"),
            location=arguments.get("location"),
            remoteOnly=bool(arguments.get("remoteOnly", False)),
            dryRun=bool(arguments.get("dryRun", False)),
        )
        out = discover_jobs(body=body, db=db, user=user, _perm=None)
        return out.model_dump() if hasattr(out, "model_dump") else dict(out)

    if name == "list_resumes":
        rows = (
            db.query(Resume)
            .filter(Resume.user_id == str(user.id))
            .order_by(Resume.updated_at.desc())
            .limit(50)
            .all()
        )
        return {
            "resumes": [
                {
                    "id": r.id,
                    "kind": r.kind,
                    "version": r.version,
                    "approved": r.approved,
                    "atsScore": r.ats_score,
                    "jobId": r.job_id,
                    "profileId": r.profile_id,
                    "language": r.language,
                    "updatedAt": r.updated_at.isoformat() if r.updated_at else None,
                }
                for r in rows
            ]
        }

    if name == "get_resume":
        from ..core.profiles import get_active_master_resume

        resume_id = str(arguments.get("resume_id") or "").strip()
        row = (
            db.query(Resume).filter(Resume.user_id == str(user.id), Resume.id == resume_id).first()
            if resume_id
            else get_active_master_resume(db, str(user.id))
        )
        if not row:
            raise ValueError("Resume not found")
        return {
            "id": row.id,
            "kind": row.kind,
            "version": row.version,
            "approved": row.approved,
            "atsScore": row.ats_score,
            "jobId": row.job_id,
            "profileId": row.profile_id,
            "language": row.language,
            "content": row.content or {},
            "groundingReport": row.grounding_report,
            "recruiterReview": row.recruiter_review,
        }

    if name == "submit_application":
        from ..core.apply import submit_application

        if arguments.get("confirm") is not True:
            raise PermissionError("Explicit confirmation (confirm=true) is required to submit an application.")
        app_id = str(arguments.get("application_id") or "").strip()
        if not app_id:
            raise ValueError("application_id is required")
        app_row = (
            db.query(Application)
            .filter(Application.id == app_id, Application.user_id == str(user.id))
            .first()
        )
        if not app_row:
            raise ValueError("Application not found")
        updated = submit_application(db, user=user, application=app_row, submitted_by="user")
        return {
            "id": updated.id,
            "jobId": updated.job_id,
            "status": updated.status,
            "appliedAt": updated.applied_at.isoformat() if updated.applied_at else None,
        }

    if name == "get_system_health":
        from ..plugins.agent.runner import AgentToolContext

        summary = AgentToolContext(db, user).get_dashboard_summary_tool({}, {})
        user_settings = get_user_settings(db, uuid.UUID(str(user.id)))
        return {
            "status": "ok",
            "service": "cios-api",
            "version": "1.0.0",
            "settings": {
                "applyMode": user_settings.mode,
                "autoCapPerDay": user_settings.auto_cap_per_day,
                "minMatch": user_settings.min_match,
                "currency": user_settings.currency,
                "autoStopped": user_settings.auto_stopped,
            },
            "dashboard": summary.get("summary") or summary,
        }

    if name == "agent_chat":
        from ..plugins.agent.runner import run_agent_chat

        message = str(arguments.get("message") or "").strip()
        if not message:
            raise ValueError("message is required")
        thread_id = arguments.get("thread_id")
        return run_agent_chat(
            db,
            user,
            message,
            thread_id=str(thread_id) if thread_id else None,
            channel="mcp",
        )

    raise KeyError(name)


def call_mcp_tool(
    db: Session,
    user: Any,
    name: str,
    arguments: dict[str, Any] | None = None,
    *,
    role: str | None = None,
) -> dict[str, Any]:
    """Execute one CIOS MCP tool and return an MCP ``CallToolResult`` dict."""
    from ..plugins.agent.runner import AgentToolContext

    args = dict(arguments or {})
    tool_name = (name or "").strip()
    catalog_by_name = {item["name"]: item for item in list_mcp_tools()}
    tool_def = catalog_by_name.get(tool_name)
    if tool_def is None:
        return {
            "content": [{"type": "text", "text": f"Unknown tool: {tool_name}"}],
            "isError": True,
        }

    validation_error = _validate_tool_arguments(tool_def.get("inputSchema") or {}, args)
    if validation_error:
        return {
            "content": [{"type": "text", "text": validation_error}],
            "isError": True,
        }

    try:
        _check_mcp_tool_access(db, user, tool_name, role)
        ctx = AgentToolContext(db, user)
        agent_tools = ctx.tools()
        if tool_name in agent_tools:
            result = agent_tools[tool_name](args, {})
        else:
            result = _execute_extra_tool(db, user, tool_name, args)
        write_audit(
            db,
            actor=f"user:{user.id}",
            action=f"mcp.server.{tool_name}",
            entity_type="mcp_tool",
            entity_id=tool_name,
            details={"argumentKeys": sorted(args.keys())},
            user_id=str(user.id),
        )
        db.commit()
        text = json.dumps(result, default=str, ensure_ascii=False)
        out: dict[str, Any] = {
            "content": [{"type": "text", "text": text}],
            "isError": False,
        }
        if isinstance(result, dict):
            out["structuredContent"] = result
        return out
    except HTTPException as exc:
        db.rollback()
        log.warning("mcp_tool_http_error", tool=tool_name, status=exc.status_code)
        return {
            "content": [{"type": "text", "text": redact_text(exc.detail)}],
            "isError": True,
        }
    except Exception as exc:  # noqa: BLE001 — surface tool failures cleanly per MCP spec
        db.rollback()
        log.warning("mcp_tool_failed", tool=tool_name, error_type=exc.__class__.__name__)
        return {
            "content": [{"type": "text", "text": redact_text(str(exc) or exc.__class__.__name__)}],
            "isError": True,
        }


def read_mcp_resource(db: Session, user: Any, uri: str) -> dict[str, Any]:
    """Read one ``cios://`` static or parameterized MCP resource."""
    from ..plugins.agent.runner import AgentToolContext

    ctx = AgentToolContext(db, user)
    if uri == "cios://dashboard":
        payload = ctx.get_dashboard_summary_tool({}, {})
    elif uri == "cios://profiles":
        payload = ctx.list_profiles_tool({}, {})
    elif uri == "cios://applications":
        payload = ctx.get_applications_tool({}, {})
    elif uri == "cios://resumes":
        payload = _execute_extra_tool(db, user, "list_resumes", {})
    elif uri.startswith("cios://job/"):
        job_id = uri[len("cios://job/"):].strip()
        if not job_id or len(job_id) > 128 or any(ch in job_id for ch in ("/", "\\", "..", " ")) or any(ord(ch) < 32 for ch in job_id):
            raise ValueError(f"Invalid job resource URI: {uri}")
        payload = ctx.get_job_tool({"job_id": job_id}, {})
    elif uri.startswith("cios://resume/"):
        resume_id = uri[len("cios://resume/"):].strip()
        if not resume_id or len(resume_id) > 128 or any(ch in resume_id for ch in ("/", "\\", "..", " ")) or any(ord(ch) < 32 for ch in resume_id):
            raise ValueError(f"Invalid resume resource URI: {uri}")
        payload = _execute_extra_tool(db, user, "get_resume", {"resume_id": resume_id})
    else:
        raise ValueError(f"Unknown resource URI: {uri}")

    return {
        "contents": [
            {
                "uri": uri,
                "mimeType": "application/json",
                "text": json.dumps(payload, default=str, ensure_ascii=False),
            }
        ]
    }


def get_mcp_prompt(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    """Render one CIOS workflow prompt for ``prompts/get``."""
    args = {k: str(v).strip() for k, v in (arguments or {}).items() if v is not None}
    prompt_def = next((p for p in _PROMPTS if p["name"] == name), None)
    if prompt_def is None:
        raise KeyError(name)

    for arg in prompt_def.get("arguments", []):
        if arg.get("required") and not args.get(arg["name"]):
            raise ValueError(f"Missing required prompt argument: {arg['name']}")

    if name == "job-hunt-brief":
        q = args.get("query") or "the active profile's target roles"
        loc = args.get("location") or "the active profile's preferred locations"
        text = (
            f"1. Call `get_dashboard_summary` and `get_profile_gaps` to inspect the active CIOS profile.\n"
            f"2. Search for roles matching {q} in {loc} using `search_jobs` (and `discover_jobs` if fresh postings are needed).\n"
            f"3. Run `check_posting` on the top 3 matches and summarize match strength, salary, and any scam/ghost signals."
        )
    elif name == "tailor-and-check":
        job_id = args["job_id"]
        text = (
            f"1. Call `get_job` for job_id='{job_id}' and `get_resume` to review the active Master Resume.\n"
            f"2. Call `tailor_resume` and `tailor_cover_letter` for job_id='{job_id}'.\n"
            f"3. Inspect grounding/ATS scores and highlight the exact tailored changes."
        )
    elif name == "interview-prep-session":
        prep_job_id = args.get("job_id")
        target = f"for job_id='{prep_job_id}'" if prep_job_id else "for the user's primary target role"
        text = (
            f"Call `get_interview_prep` and `get_skills_gap` {target}, then walk me through "
            f"targeted interview questions, grounded STAR talking points, and any skill gaps to address."
        )
    elif name == "weekly-pipeline-review":
        text = (
            "1. Call `get_dashboard_summary`, `get_applications`, and `list_contacts`.\n"
            "2. Summarize pipeline bottlenecks, stale applications, and pending follow-ups.\n"
            "3. Draft follow-up messages with `draft_followup` where helpful (never send automatically)."
        )
    else:
        raise KeyError(name)

    return {
        "description": prompt_def["description"],
        "messages": [
            {
                "role": "user",
                "content": {"type": "text", "text": text},
            }
        ],
    }


def _jsonrpc_ok(req_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _jsonrpc_err(req_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle_jsonrpc_message(
    msg: Any,
    *,
    db: Session,
    user: Any,
    role: str | None = None,
) -> tuple[dict[str, Any] | None, bool]:
    """Process one JSON-RPC 2.0 request/notification.

    Returns ``(response_dict_or_None, is_initialize)``. Notifications (requests
    without an ``id``) return ``None`` so HTTP returns 202 and stdio emits nothing.
    """
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return _jsonrpc_err(None, -32600, "Invalid Request"), False

    method = msg.get("method")
    if not isinstance(method, str) or not method:
        return _jsonrpc_err(msg.get("id"), -32600, "Invalid Request"), False

    has_id = "id" in msg and msg.get("id") is not None
    req_id = msg.get("id")
    raw_params = msg.get("params")
    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}

    if not has_id:
        # Notifications (e.g. notifications/initialized, notifications/cancelled)
        return None, False

    if method == "initialize":
        requested = str(params.get("protocolVersion") or "").strip()
        protocol = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else MCP_PROTOCOL_VERSION
        return (
            _jsonrpc_ok(
                req_id,
                {
                    "protocolVersion": protocol,
                    "capabilities": {
                        "tools": {"listChanged": False},
                        "resources": {"subscribe": False, "listChanged": False},
                        "prompts": {"listChanged": False},
                    },
                    "serverInfo": SERVER_INFO,
                    "instructions": (
                        "CIOS local MCP server. Use tools to search/discover jobs, tailor resumes "
                        "and cover letters, inspect ATS/posting signals, manage CRM applications "
                        "and profiles, and drive browser automation. Final application submission "
                        "requires confirm=true."
                    ),
                },
            ),
            True,
        )

    if method == "ping":
        return _jsonrpc_ok(req_id, {}), False

    if method == "tools/list":
        return _jsonrpc_ok(req_id, {"tools": list_mcp_tools()}), False

    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or not name.strip():
            return _jsonrpc_err(req_id, -32602, "Invalid params: 'name' is required"), False
        arguments = params.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            return _jsonrpc_err(req_id, -32602, "Invalid params: 'arguments' must be an object"), False
        return _jsonrpc_ok(req_id, call_mcp_tool(db, user, name, arguments, role=role)), False

    if method == "resources/list":
        return _jsonrpc_ok(req_id, {"resources": list(_RESOURCES)}), False

    if method == "resources/templates/list":
        return _jsonrpc_ok(req_id, {"resourceTemplates": list(_RESOURCE_TEMPLATES)}), False

    if method == "resources/read":
        uri = params.get("uri")
        if not isinstance(uri, str) or not uri.strip():
            return _jsonrpc_err(req_id, -32602, "Invalid params: 'uri' is required"), False
        try:
            return _jsonrpc_ok(req_id, read_mcp_resource(db, user, uri.strip())), False
        except ValueError as exc:
            return _jsonrpc_err(req_id, -32602, str(exc)), False

    if method == "prompts/list":
        return _jsonrpc_ok(req_id, {"prompts": list(_PROMPTS)}), False

    if method == "prompts/get":
        name = params.get("name")
        if not isinstance(name, str) or not name.strip():
            return _jsonrpc_err(req_id, -32602, "Invalid params: 'name' is required"), False
        arguments = params.get("arguments")
        if arguments is not None and not isinstance(arguments, dict):
            return _jsonrpc_err(req_id, -32602, "Invalid params: 'arguments' must be an object"), False
        try:
            return _jsonrpc_ok(req_id, get_mcp_prompt(name.strip(), arguments)), False
        except KeyError:
            return _jsonrpc_err(req_id, -32602, f"Unknown prompt: {name}"), False
        except ValueError as exc:
            return _jsonrpc_err(req_id, -32602, str(exc)), False

    return _jsonrpc_err(req_id, -32601, f"Method not found: {method}"), False
