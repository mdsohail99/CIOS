"""Assistant (agent) plugin package (spec §17).

Flat modules moved whole from src/agent/ (design §3.3): the runner,
the browser session store, and the service loader. Prompts live in
``prompts/`` alongside them, as before.
"""
from .router import router

__all__ = ["router"]
