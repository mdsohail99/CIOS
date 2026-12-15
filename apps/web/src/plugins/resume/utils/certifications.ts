import type { ResumeCertification } from '../../../lib/types';

/** Coerce stored certification rows (objects, legacy strings, or malformed maps) to the ResumeCertification shape. */
export function normalizeCertifications(raw: unknown): ResumeCertification[] {
  if (!Array.isArray(raw)) return [];
  const out: ResumeCertification[] = [];
  for (const item of raw) {
    if (typeof item === 'string') {
      const name = item.trim();
      if (name) out.push({ name });
      continue;
    }
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const name = String(rec.name ?? rec.title ?? '').trim();
    if (!name) continue;
    const issuer = rec.issuer != null ? String(rec.issuer).trim() : '';
    const year = rec.year != null ? String(rec.year).trim() : '';
    out.push({ name, ...(issuer ? { issuer } : {}), ...(year ? { year } : {}) });
  }
  return out;
}
