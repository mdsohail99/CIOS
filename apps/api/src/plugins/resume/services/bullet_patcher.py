"""Surgical single-block / bullet patcher with grounding and structural invariants."""
from __future__ import annotations

import copy
import re
from typing import Any

from .fact_provenance import (
    build_ground_corpus,
    find_ungrounded_facts,
    sanitize_text_injections,
    summarize,
)
from .tailoring_blocks import (
    BULLET,
    CANDIDATE_HEADING,
    EDUCATION,
    EXPERIENCE_ROLE,
    SALUTATION,
    SECTION_HEADING,
    SEPARATOR,
    SIGNOFF,
    SKILLS_ROW,
    Block,
    _is_separator,
    _is_signoff,
    blocks_by_id,
)

_H1_RE = re.compile(r"^#\s+\S")
_H2_RE = re.compile(r"^##\s+\S")
_BULLET_RE = re.compile(r"^[*\-+]\s+\S")
_TABLE_RE = re.compile(r"^\|.*\|$")
_BOLD_RE = re.compile(r"^\*\*.+\*\*")
_SALUTATION_RE = re.compile(
    r"^(dear\b|to whom it may concern\b|sehr geehrte\b|madame\b|estimad[oa]\b)",
    re.IGNORECASE,
)
_HEADING_ANY_RE = re.compile(r"^#{1,6}\s")
_ORDERED_LIST_RE = re.compile(r"^\d+\.\s")
_HR_ANY_RE = re.compile(r"^([-*_])(?:\s*\1){2,}$")

_SINGLE_LINE_BLOCKS = frozenset({
    BULLET,
    CANDIDATE_HEADING,
    SECTION_HEADING,
    EXPERIENCE_ROLE,
    SKILLS_ROW,
    EDUCATION,
    SEPARATOR,
    SALUTATION,
})


def _reject_injected_markdown_lines(btype: str, text: str) -> None:
    for raw_line in text.split("\n"):
        line_s = raw_line.strip()
        if not line_s:
            continue
        if _HEADING_ANY_RE.match(line_s) and btype not in (CANDIDATE_HEADING, SECTION_HEADING):
            raise ValueError("replacement text cannot introduce markdown headings")
        if (_BULLET_RE.match(line_s) or _ORDERED_LIST_RE.match(line_s)) and btype != BULLET:
            raise ValueError("replacement text cannot introduce list items")
        if (_is_separator(line_s) or _HR_ANY_RE.match(line_s)) and btype != SEPARATOR:
            raise ValueError("replacement text cannot introduce horizontal rules")
        if _TABLE_RE.match(line_s) and btype != SKILLS_ROW:
            raise ValueError("replacement text cannot introduce table rows")
        if _BOLD_RE.match(line_s) and btype != EXPERIENCE_ROLE:
            raise ValueError("replacement text cannot introduce bold role headers")
        if line_s.startswith((">", "```")):
            raise ValueError("replacement text cannot introduce blockquotes or code fences")


def normalize_block_text(block: Block, new_text: str) -> str:
    """Keep the block's structural marker so a patch cannot mutate layout."""
    text = (new_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError("replacement text cannot be empty")
    btype = block.block_type
    if btype in _SINGLE_LINE_BLOCKS and "\n" in text:
        raise ValueError(f"{btype} block cannot contain multiple lines")
    if btype == BULLET and not _BULLET_RE.match(text):
        if _HEADING_ANY_RE.match(text) or _is_separator(text) or _HR_ANY_RE.match(text):
            raise ValueError("bullet replacement cannot introduce structural markdown")
        text = f"- {text}"
    elif btype == CANDIDATE_HEADING and not _H1_RE.match(text):
        text = f"# {text}"
    elif btype == SECTION_HEADING and not _H2_RE.match(text):
        text = f"## {text}"
    elif btype == EXPERIENCE_ROLE and not _BOLD_RE.match(text):
        text = f"**{text}**"
    elif btype == SKILLS_ROW and not _TABLE_RE.match(text):
        raise ValueError("a skills row must remain a markdown table row")
    elif btype == SEPARATOR and not _is_separator(text):
        raise ValueError("a separator block must remain a horizontal rule")
    elif btype == SALUTATION and not _SALUTATION_RE.match(text):
        raise ValueError("a salutation must keep a valid opening salutation")
    elif btype == SIGNOFF and not _is_signoff(text):
        raise ValueError("a sign-off must remain a closing phrase")
    _reject_injected_markdown_lines(btype, text)
    return text


def resolve_block(blocks: list[Block], block_id_or_idx: int | str) -> tuple[int, Block]:
    if isinstance(block_id_or_idx, bool):
        raise TypeError("block_id_or_idx must be a block id or a zero-based index")
    if isinstance(block_id_or_idx, int):
        if block_id_or_idx < 0 or block_id_or_idx >= len(blocks):
            raise KeyError(f"block index out of range: {block_id_or_idx}")
        return block_id_or_idx, blocks[block_id_or_idx]
    if isinstance(block_id_or_idx, str) and block_id_or_idx.strip():
        block = blocks_by_id(blocks).get(block_id_or_idx.strip())
        if block is None:
            raise KeyError(f"unknown block id: {block_id_or_idx!r}")
        return blocks.index(block), block
    raise ValueError("block_id_or_idx must be a block id or a zero-based index")


def patch_block(blocks: list[Block], block_id_or_idx: int | str, new_text: str) -> list[Block]:
    """Replace one block, preserving its order, type, and blank-line gap."""
    index, block = resolve_block(blocks, block_id_or_idx)
    text = normalize_block_text(block, new_text)
    patched = list(blocks)
    patched[index] = Block.make(
        block.document_type, block.block_type, block.order, text, block.gap_before
    )
    return patched


def patch_resume_bullet(
    blocks: list[Block],
    block_id_or_idx: int | str,
    new_text: str,
    *,
    master_text: str,
    target_company: str = "",
    target_role: str = "",
    target_language: str = "en",
) -> list[Block]:
    """Patch one resume block only if clean and every hard fact is grounded in ``master_text``."""
    clean_text, inj = sanitize_text_injections(new_text)
    if inj or not clean_text:
        raise ValueError("control tags or markdown injections are not allowed in bullet patch")
    corpus = build_ground_corpus(
        master_resume=master_text,
        job_title=target_role,
        job_company=target_company,
        profile={},
    )
    prov = find_ungrounded_facts(clean_text, corpus, target_language=target_language)
    if prov["total"] > 0:
        raise ValueError(f"ungrounded facts in bullet patch: {summarize(prov)}")
    return patch_block(blocks, block_id_or_idx, clean_text)


def patch_structured_bullets(
    master_content: dict[str, Any],
    *,
    summary_update: str | None = None,
    detail_updates: dict[int, str] | None = None,
    master_text: str = "",
    target_company: str = "",
    target_role: str = "",
    target_language: str = "en",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Apply vetted summary / experience detail updates onto a copy of ``master_content``.

    Any update introducing an ungrounded hard fact is rejected individually and
    returned in ``rejected`` while preserving the master's truthful text.
    """
    patched = copy.deepcopy(master_content or {})
    corpus = build_ground_corpus(
        master_resume=master_text,
        job_title=target_role,
        job_company=target_company,
        profile={},
    )
    rejected: list[dict[str, Any]] = []

    if summary_update and summary_update.strip():
        clean_sum, sum_inj = sanitize_text_injections(summary_update)
        for inj_item in sum_inj:
            rejected.append({"field": "summary", **inj_item})
        if clean_sum:
            prov = find_ungrounded_facts(clean_sum, corpus, target_language=target_language)
            if prov["total"] == 0:
                patched["summary"] = clean_sum
            else:
                rejected.append(
                    {
                        "field": "summary",
                        "claim": clean_sum,
                        "reasons": summarize(prov),
                        "ungrounded": prov,
                    }
                )

    exp = patched.get("experience") or []
    for idx, replacement in (detail_updates or {}).items():
        if not isinstance(idx, int) or idx < 0 or idx >= len(exp) or not isinstance(exp[idx], dict):
            continue
        clean_rep, rep_inj = sanitize_text_injections(replacement or "")
        for inj_item in rep_inj:
            rejected.append({"field": f"experience[{idx}]", **inj_item})
        if not clean_rep:
            continue
        prov = find_ungrounded_facts(clean_rep, corpus, target_language=target_language)
        if prov["total"] == 0:
            if "bullets" in exp[idx] and isinstance(exp[idx]["bullets"], list):
                lines = [re.sub(r"^[*\-+]\s+", "", ln.strip()) for ln in clean_rep.splitlines() if ln.strip()]
                if lines:
                    exp[idx]["bullets"] = lines
            else:
                exp[idx]["detail"] = clean_rep
        else:
            rejected.append(
                {
                    "field": f"experience[{idx}]",
                    "claim": clean_rep,
                    "reasons": summarize(prov),
                    "ungrounded": prov,
                }
            )

    return patched, rejected
