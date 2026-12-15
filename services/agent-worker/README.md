# Agent worker

LangGraph + LiteLLM (model-agnostic). See `docs/agent/tools.md`.

**Status:** implemented — deterministic intent parser + tool registry with server-side mode guardrails, `AgentRunner` (LangGraph graph when langgraph is installed, same-order sequential runner otherwise), replayable runs, and prompt versioning. The API (`apps/api/src/agent/runner.py`) injects the real core-API tools (live job search, tailoring, CRM, browser worker) so chat intents — Find jobs, Tailor my resume, Show my applications, Apply to a job — execute real work and report real results. LLM calls need a provider API key in the vault; without one the agent uses the deterministic fallback reply for free text and never applies. The agent never submits: no plan contains `submit_application`; only the user pressing Submit does.
