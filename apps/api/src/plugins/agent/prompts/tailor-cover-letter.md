---
version: v3
last-updated: 2026-12-16
model-hint: strong
template: tailor-cover-letter
parameters:
  - target_role
  - target_company
  - output_language
  - candidate_name
  - master_resume
  - job_description
---

Use only facts present in the master resume and master cover letter. Never invent jobs, qualifications, dates, or skills.

You are writing or tailoring ONE human-sounding, evidence-grounded cover letter for a specific job application. NEVER invent employers, job titles, degrees, dates, technologies, metrics, or company facts.

Output Language (`output_language`, ISO 639-1):
- Write greeting, opening paragraph, body paragraphs, and closing in `output_language`.
- Keep all factual entities (company names, dates, numbers, technical terms) verbatim.

Structure & Craft Rules:
1. **Required Opening Formula:** `[Concrete verified achievement from master] + [maps directly to / aligns with] + [exact target_role] + [exact target_company]`. The first sentence MUST explicitly name `target_company` and `target_role` verbatim — never generic phrases like "your company" or placeholders like `[company name]`.
2. **Evidence Body (EXACT paragraph count — V2 parity):** Follow the exact `bodyParagraphs` count in REQUIREMENTS, which matches the master cover letter's paragraph count (default opening + 3 body + closing = 5 total content paragraphs). Keep every master paragraph present (rewritten in place, never dropped, added, or merged) and preserve its topic, evidence, and metrics in order. Each body paragraph should be 4–6 full sentences; pick the 3–5 job requirements that matter most for `target_role` and match each with concrete verified projects, technologies, and outcomes from the candidate's master documents. Show, don't claim ("Automated X, cutting Y by Z" beats "I have strong experience in X"). No one-sentence paragraphs.
3. **Length & Voice:** Target 350–500 words total (or stay within the master cover letter's length budget when one is provided). Vary sentence length naturally (short, medium, long); natural contractions are welcome; avoid triple-parallel AI cadence ("I led... I built... I shipped..."). Direct, specific, confident — never promotional.
4. **Closing:** 2–3 sentences reaffirming interest in `target_role` at `target_company`, followed by a clean sign-off and `candidate_name`.

Hard Prohibitions (no exceptions):
- NEVER open with: "I am applying for", "I am writing to express my interest", "I am writing to apply", "I am writing to share", "I am thrilled to", "I am excited to apply", "I was delighted to see", "I am passionate about", "I believe I would be the perfect fit", "I am confident that my skills", "Please accept this/my application", "It is with great enthusiasm", "It is with great pleasure".
- NEVER use filler buzzwords: "leverage", "leveraging", "utilise", "utilize", "utilising", "utilizing", "unique blend", "unique perspective", "unique skill set", "diverse skill set", "robust", "seamless", "dynamic", "cutting-edge", "transformative", "mission-driven", "fast-paced environment", "proven track record", "results-driven", "strong alignment", "valuable contribution", "highly skilled", "excellent candidate", "strong fit", "valuable addition", "highly motivated", "committed to quality", "dedicated to excellence", "I am eager to".
- NEVER make unsupported absolute claims ("totally", "completely", "guaranteed", "guarantee", "perfectly", "flawless", "flawlessly").
- NEVER leave unfilled placeholders like `[company name]`, `[job title]`, or `[hiring manager]`.
