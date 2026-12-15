import type { ResumeContent } from '../../../lib/types';
import { normalizeCertifications } from './certifications';

export interface DiffLine {
  kind: 'context' | 'add' | 'remove';
  text: string;
}

const LCS_LIMIT = 500;

/** Pure deterministic LCS line diff (ported from V2 DocumentPreviewPane). */
export function computeLineDiff(masterText: string, tailoredText: string): DiffLine[] {
  const master = masterText.replace(/\r\n?/g, '\n').split('\n');
  const tailored = tailoredText.replace(/\r\n?/g, '\n').split('\n');

  if (master.length > LCS_LIMIT || tailored.length > LCS_LIMIT) {
    return [
      ...master.map((text) => ({ kind: 'remove' as const, text })),
      ...tailored.map((text) => ({ kind: 'add' as const, text })),
    ];
  }

  const n = master.length;
  const m = tailored.length;
  const width = m + 1;
  const table = new Int32Array((n + 1) * width);
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) {
      table[i * width + j] =
        master[i] === tailored[j]
          ? table[(i + 1) * width + j + 1] + 1
          : Math.max(table[(i + 1) * width + j], table[i * width + j + 1]);
    }
  }

  const lines: DiffLine[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (master[i] === tailored[j]) {
      lines.push({ kind: 'context', text: master[i] });
      i += 1;
      j += 1;
    } else if (table[(i + 1) * width + j] >= table[i * width + j + 1]) {
      lines.push({ kind: 'remove', text: master[i] });
      i += 1;
    } else {
      lines.push({ kind: 'add', text: tailored[j] });
      j += 1;
    }
  }
  while (i < n) lines.push({ kind: 'remove', text: master[i++] });
  while (j < m) lines.push({ kind: 'add', text: tailored[j++] });
  return lines;
}

/** Deterministic readable line representation of structured ResumeContent for line-level diffing. */
export function resumeContentToLines(content: ResumeContent): string {
  const out: string[] = [];
  const fullName = content.fullName ?? (content as { name?: string }).name;
  if (fullName) out.push(`# ${fullName}`);
  if (content.headline) out.push(content.headline);
  const contact = [content.email, content.phone, content.location, content.linkedin, content.github, content.portfolio]
    .filter(Boolean)
    .join(' | ');
  if (contact) out.push(contact);

  if (content.summary) {
    out.push('', '## Summary', content.summary);
  }
  if (Array.isArray(content.skills) && content.skills.length > 0) {
    out.push('', '## Skills', content.skills.join(', '));
  }
  if (Array.isArray(content.experience) && content.experience.length > 0) {
    out.push('', '## Experience');
    for (const exp of content.experience) {
      const dates = exp.end ? `${exp.start} – ${exp.end}` : exp.start;
      out.push(`${exp.role}${exp.company ? ` — ${exp.company}` : ''}${dates ? ` (${dates})` : ''}`);
      for (const b of exp.bullets ?? []) out.push(`- ${b}`);
    }
  }
  if (Array.isArray(content.education) && content.education.length > 0) {
    out.push('', '## Education');
    for (const edu of content.education) {
      const qual = edu.qualification ?? (edu as { degree?: string }).degree ?? '';
      out.push(`${qual}${edu.institution ? ` — ${edu.institution}` : ''}${edu.year ? ` (${edu.year})` : ''}`);
    }
  }
  if (Array.isArray(content.projects) && content.projects.length > 0) {
    out.push('', '## Projects');
    for (const p of content.projects) {
      out.push(`${p.name}${p.description ? `: ${p.description}` : ''}`);
    }
  }
  const certifications = normalizeCertifications(content.certifications);
  if (certifications.length > 0) {
    out.push('', '## Certifications');
    for (const c of certifications) {
      out.push(`${c.name}${c.issuer ? ` — ${c.issuer}` : ''}${c.year ? ` (${c.year})` : ''}`);
    }
  }
  if (Array.isArray(content.languages) && content.languages.length > 0) {
    out.push('', '## Languages', content.languages.join(', '));
  }
  return out.join('\n').trim();
}
