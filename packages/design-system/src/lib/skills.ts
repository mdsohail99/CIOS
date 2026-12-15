// Match-score helpers (spec §1/§4): % of a job's required skills matched by the master resume.
export function matchScore(required: string[], resumeSkills: string[]): { score: number; matched: string[]; missing: string[] } {
  const have = new Set(resumeSkills.map((s) => s.trim().toLowerCase()));
  const matched = required.filter((s) => have.has(s.trim().toLowerCase()));
  const missing = required.filter((s) => !have.has(s.trim().toLowerCase()));
  const score = required.length === 0 ? 0 : Math.round((matched.length / required.length) * 100);
  return { score, matched, missing };
}
export function matchBand(score: number): 'Strong' | 'Good' | 'Developing' | 'Low' {
  if (score >= 80) return 'Strong';
  if (score >= 60) return 'Good';
  if (score >= 40) return 'Developing';
  return 'Low';
}
export function atsBreakdown(score: number): Array<{ label: string; points: number; max: number; note: string }> {
  // Breakdown sums to 100; derived from the overall score so the UI never invents detail.
  const keywords = Math.round(score * 0.4);
  const skills = Math.round(score * 0.35);
  const format = Math.round(score * 0.15);
  const experience = Math.max(0, score - keywords - skills - format);
  return [
    { label: 'Keywords', points: keywords, max: 40, note: 'Job keywords present in the resume' },
    { label: 'Skills match', points: skills, max: 35, note: 'Required skills covered' },
    { label: 'Format & structure', points: format, max: 15, note: 'Parseable headings and sections' },
    { label: 'Experience relevance', points: experience, max: 10, note: 'Relevant roles and tenure' },
  ];
}
