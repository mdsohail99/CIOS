---
version: v2
last-updated: 2026-12-04
model-hint: fast
template: ats-check
parameters:
  - output_language
  - master_resume
  - tailored_resume
  - job_description
---

Score the tailored resume against the job ad deterministically. Base 55 + matched/total*42.
Also report weighted required vs nice-to-have keyword coverage, missing gaps (never invented), and `output_language` consistency without adding unsupported technologies.
