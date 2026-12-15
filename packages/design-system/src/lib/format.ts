import type { Salary } from '@cios/shared-types';

/** Format a number as money in the given currency and locale. The
 * locale defaults to the runtime/browser default when omitted —
 * never a hardcoded locale. An unknown currency falls back to a
 * plain grouped number so a bad stored value never crashes a page. */
export function formatMoney(amount: number, currency: string | null | undefined, locale?: string): string {
  const loc = locale || undefined;
  if (currency) {
    try {
      return new Intl.NumberFormat(loc, { style: 'currency', currency, maximumFractionDigits: 0 }).format(amount);
    } catch {
      // Invalid currency code: fall through to a plain number.
    }
  }
  return new Intl.NumberFormat(loc, { maximumFractionDigits: 0 }).format(amount);
}

const PERIOD_SUFFIX: Record<string, string> = {
  hour: '/hr',
  day: '/day',
  week: '/wk',
  month: '/mo',
  year: '/yr',
  annual: '/yr',
};

export function formatSalary(salary: Salary, locale?: string, undisclosedLabel = 'Salary not disclosed'): string {
  if (!salary.disclosed || (salary.min == null && salary.max == null)) return undisclosedLabel;
  const period = salary.payPeriod ? (PERIOD_SUFFIX[String(salary.payPeriod).toLowerCase()] ?? '') : '';
  const fmt = (n: number) => formatMoney(n, salary.currency, locale);
  if (salary.min != null && salary.max != null) return `${fmt(salary.min)} – ${fmt(salary.max)}${period}`;
  const v = salary.min ?? salary.max ?? 0;
  return `${fmt(v)}${period}`;
}

export function formatDate(iso: string | null | undefined, locale?: string): string {
  if (!iso) return '—';
  return new Intl.DateTimeFormat(locale || undefined, { dateStyle: 'medium' }).format(new Date(iso));
}
export function formatDateTime(iso: string | null | undefined, locale?: string): string {
  if (!iso) return '—';
  return new Intl.DateTimeFormat(locale || undefined, { dateStyle: 'medium', timeStyle: 'short' }).format(new Date(iso));
}
export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return '—';
  const diff = Date.now() - new Date(iso).getTime();
  const days = Math.floor(diff / 86400000);
  if (days <= 0) return 'Today';
  if (days === 1) return 'Yesterday';
  if (days < 30) return `${days} days ago`;
  return formatDate(iso);
}
/** Whole days since a posting date (negative when the date is in the future). */
export function postedDaysAgo(iso: string | null | undefined): number | null {
  if (!iso) return null;
  return Math.floor((Date.now() - new Date(iso).getTime()) / 86400000);
}
/** Location line for a job: the location text, plus "Remote" only when
 * the job is remote and the location does not already say so — a
 * location such as "Remote — worldwide" must never render "Remote" twice. */
export function formatJobLocation(job: { location: string; remote: boolean }): string {
  const seen = new Set<string>();
  const parts = job.location
    .split(',')
    .map((p) => p.trim())
    .filter((p) => {
      if (!p) return false;
      const norm = p.toLowerCase();
      if (seen.has(norm)) return false;
      if (norm === 'us' && seen.has('united states')) return false;
      if (norm === 'uk' && (seen.has('united kingdom') || seen.has('great britain'))) return false;
      seen.add(norm);
      return true;
    });
  const clean = parts.join(', ') || job.location;
  return job.remote && !/remote/i.test(clean) ? `${clean} · Remote` : clean;
}

/** Plain-language label for how long ago a job was posted. */
export function postedAgoLabel(iso: string | null | undefined): string {
  const days = postedDaysAgo(iso);
  if (days == null) return 'Posted date unknown';
  if (days <= 0) return 'Posted today';
  if (days === 1) return 'Posted 1 day ago';
  return `Posted ${days} days ago`;
}
/** Response rate: the share of applications sent that received a reply, as a %. */
export function responseRate(replied: number, total: number): number {
  if (total <= 0) return 0;
  return Math.round((replied / total) * 100);
}
export function scamLabel(score: number): 'Low' | 'Medium' | 'High' {
  if (score >= 60) return 'High';
  if (score >= 30) return 'Medium';
  return 'Low';
}
