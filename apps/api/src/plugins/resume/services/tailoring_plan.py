"""Structured tailoring edit-plan schema, validation, and deterministic planning.

Active in ``document_tailor.py``:
- ``build_allowed_facts``: extracts deterministic master fact IDs for prompts.
- ``build_tailoring_plan``: builds the Plan-stage telemetry summary.

Retained for structured edit-plan compatibility (tested exports):
- ``EditPlan``, ``Replacement``, ``Reorder``, ``SourceFactReference``, ``EditPlanError``
- ``parse_edit_plan``, ``assert_grounded``, ``apply_edit_plan``, ``render``
"""
from __future__ import annotations

import json
import re
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .fact_provenance import (
    build_ground_corpus,
    extract_employers,
    extract_numbers,
    extract_technologies,
    extract_years,
    find_ungrounded_facts,
    summarize,
)
from .tailoring_blocks import Block, blocks_by_id, reconstruct_markdown

REQUIRED_NON_EMPTY_TYPES = frozenset({"candidate_heading", "salutation", "sign_off"})


class EditPlanError(ValueError):
    """Raised when a model edit plan is malformed, invalid, or ungrounded."""


class SourceFactReference(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fact_id: str


class Replacement(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block_id: str
    new_text: str
    fact_refs: list[SourceFactReference] = Field(default_factory=list)


class Reorder(BaseModel):
    model_config = ConfigDict(extra="forbid")
    block_ids: list[str] = Field(min_length=2)


class EditPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_type: str
    replacements: list[Replacement] = Field(default_factory=list)
    reorders: list[Reorder] = Field(default_factory=list)


def build_allowed_facts(master_text: str) -> dict[str, str]:
    """Map deterministic fact IDs to hard facts present in the master doc."""
    facts: dict[str, str] = {}
    for value in sorted(extract_employers(master_text)):
        facts[f"employer::{value}"] = value
    for value in sorted(extract_numbers(master_text)):
        facts[f"metric::{value}"] = value
    for value in sorted(extract_years(master_text)):
        facts[f"year::{value}"] = value
    for value in sorted(extract_technologies(master_text)):
        facts[f"tech::{value}"] = value
    return facts


def _strip_fences(raw: str) -> str:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:[a-zA-Z0-9_-]*)\s*\n", "", text)
        text = re.sub(r"\n?```$", "", text).strip()
    return text


def parse_edit_plan(
    raw: str,
    *,
    blocks: list[Block],
    document_type: str,
    allowed_fact_ids: set[str] | None = None,
) -> EditPlan:
    """Parse and validate a JSON edit plan against the master blocks."""
    text = _strip_fences(raw)
    try:
        data = json.loads(text)
    except (ValueError, TypeError) as exc:
        raise EditPlanError(f"edit plan is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise EditPlanError("edit plan must be a JSON object")

    try:
        plan = EditPlan.model_validate(data)
    except ValidationError as exc:
        raise EditPlanError(f"edit plan failed schema validation: {exc}") from exc

    if plan.document_type != document_type:
        raise EditPlanError(f"edit plan document_type '{plan.document_type}' != '{document_type}'")

    by_id = blocks_by_id(blocks)
    seen: set[str] = set()
    for rep in plan.replacements:
        if rep.block_id not in by_id:
            raise EditPlanError(f"unknown block_id in replacement: {rep.block_id}")
        if rep.block_id in seen:
            raise EditPlanError(f"duplicate replacement for block: {rep.block_id}")
        seen.add(rep.block_id)
        block = by_id[rep.block_id]
        if block.block_type in REQUIRED_NON_EMPTY_TYPES and not rep.new_text.strip():
            raise EditPlanError(f"required block cannot be emptied: {rep.block_id}")
        if allowed_fact_ids is not None:
            for ref in rep.fact_refs:
                if ref.fact_id not in allowed_fact_ids:
                    raise EditPlanError(f"fact_ref '{ref.fact_id}' is not an allowed master fact")

    for ro in plan.reorders:
        if len(set(ro.block_ids)) != len(ro.block_ids):
            raise EditPlanError("reorder contains duplicate block ids")
        for bid in ro.block_ids:
            if bid not in by_id:
                raise EditPlanError(f"unknown block_id in reorder (out of range): {bid}")

    return plan


def assert_grounded(
    new_text: str,
    master_text: str,
    *,
    target_company: str = "",
    target_role: str = "",
    target_language: str = "en",
) -> None:
    """Reject replacement text introducing ungrounded employers, metrics, dates, or tech."""
    corpus = build_ground_corpus(
        master_resume=master_text,
        master_cover=master_text,
        job_title=target_role or "",
        job_company=target_company or "",
        profile={},
    )
    ungrounded = find_ungrounded_facts(new_text, corpus, target_language=target_language)
    if ungrounded.get("total"):
        raise EditPlanError(f"invented facts in replacement: {summarize(ungrounded)}")


def apply_edit_plan(
    blocks: list[Block],
    plan: EditPlan,
    *,
    master_text: str,
    target_company: str = "",
    target_role: str = "",
    target_language: str = "en",
    enforce_grounded: bool = True,
) -> list[Block]:
    """Apply a validated EditPlan to the master block list and return updated blocks."""
    new_blocks = list(blocks)
    index_by_id = {b.block_id: i for i, b in enumerate(new_blocks)}

    for rep in plan.replacements:
        idx = index_by_id[rep.block_id]
        original = new_blocks[idx]
        if enforce_grounded:
            assert_grounded(
                rep.new_text,
                master_text,
                target_company=target_company,
                target_role=target_role,
                target_language=target_language,
            )
        new_blocks[idx] = Block.make(
            original.document_type,
            original.block_type,
            original.order,
            rep.new_text,
            original.gap_before,
        )

    for ro in plan.reorders:
        slots = sorted(index_by_id[bid] for bid in ro.block_ids)
        reordered = [new_blocks[index_by_id[bid]] for bid in ro.block_ids]
        for slot, block in zip(slots, reordered):
            new_blocks[slot] = block

    return new_blocks


def render(blocks: list[Block], plan: EditPlan, *, master_text: str, **kwargs: Any) -> str:
    """Apply an EditPlan and reconstruct Markdown once."""
    return reconstruct_markdown(apply_edit_plan(blocks, plan, master_text=master_text, **kwargs))


def build_tailoring_plan(
    *,
    master_text: str,
    blocks: list[Block],
    matched_skills: list[str],
    missing_skills: list[str],
    target_role: str,
    target_company: str,
    target_language: str,
) -> dict[str, Any]:
    """Create a deterministic Plan summary used for Plan->Rewrite->Verify telemetry & prompts."""
    allowed_facts = build_allowed_facts(master_text)
    return {
        "targetRole": target_role,
        "targetCompany": target_company,
        "targetLanguage": target_language,
        "blockCount": len(blocks),
        "allowedFactIds": sorted(allowed_facts.keys()),
        "allowedFactCount": len(allowed_facts),
        "matchedSkills": list(matched_skills),
        "missingSkills": list(missing_skills),
        "strategy": (
            f"Emphasize matched skills ({', '.join(matched_skills[:6]) or 'core experience'}) "
            f"in summary and role highlights; record gaps ({', '.join(missing_skills[:6]) or 'none'}) "
            f"without fabricating unsupported claims."
        ),
    }
