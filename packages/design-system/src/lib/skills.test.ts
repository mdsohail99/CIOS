import { describe, it, expect } from 'vitest';
import { matchScore, matchBand, atsBreakdown } from './skills';
import { formatSalary, responseRate, scamLabel } from './format';

describe('matchScore', () => {
  it('computes % of required skills matched', () => {
    const r = matchScore(['TypeScript', 'React', 'Go'], ['typescript', 'react']);
    expect(r.score).toBe(67); expect(r.matched).toEqual(['TypeScript', 'React']); expect(r.missing).toEqual(['Go']);
  });
  it('is 0 with no required skills', () => { expect(matchScore([], ['x']).score).toBe(0); });
  it('bands correctly', () => { expect(matchBand(85)).toBe('Strong'); expect(matchBand(65)).toBe('Good'); expect(matchBand(45)).toBe('Developing'); expect(matchBand(10)).toBe('Low'); });
  it('ATS breakdown sums to the score', () => {
    const total = atsBreakdown(80).reduce((s, b) => s + b.points, 0);
    expect(total).toBe(80);
  });
});
describe('format', () => {
  it('formats an AUD salary range with pay period', () => {
    expect(formatSalary({ currency: 'AUD', min: 140000, max: 170000, payPeriod: 'year', disclosed: true })).toContain('140,000');
  });
  it('formats a USD salary in the user locale, not a hardcoded one', () => {
    const usd = formatSalary({ currency: 'USD', min: 120000, max: 140000, payPeriod: 'year', disclosed: true }, 'en-US');
    expect(usd).toContain('120,000');
    expect(usd).not.toContain('AUD');
    // German locale groups with dots and uses the euro sign.
    const eur = formatSalary({ currency: 'EUR', min: 80000, max: 100000, payPeriod: 'year', disclosed: true }, 'de-DE');
    expect(eur).toContain('80.000');
  });
  it('formats a disclosed salary with no known currency as a plain number', () => {
    const out = formatSalary({ currency: null, min: 120000, max: 140000, payPeriod: 'year', disclosed: true });
    expect(out).toContain('120,000');
    expect(out).not.toContain('$');
  });
  it('flags undisclosed salary', () => {
    expect(formatSalary({ currency: 'AUD', min: null, max: null, payPeriod: 'year', disclosed: false })).toBe('Salary not disclosed');
  });
  it('never renders literal "undefined" when payPeriod is missing, null, or unmapped', () => {
    const missing = formatSalary({ currency: null, min: 140000, max: 264000, payPeriod: undefined as unknown as 'year', disclosed: true }, 'en-US');
    expect(missing).toBe('140,000 – 264,000');
    expect(missing).not.toContain('undefined');

    const nulled = formatSalary({ currency: 'USD', min: 140000, max: null, payPeriod: null as unknown as 'year', disclosed: true }, 'en-US');
    expect(nulled).toBe('$140,000');
    expect(nulled).not.toContain('undefined');

    const unknown = formatSalary({ currency: null, min: 140000, max: 264000, payPeriod: 'fortnight' as unknown as 'year', disclosed: true }, 'en-US');
    expect(unknown).toBe('140,000 – 264,000');
    expect(unknown).not.toContain('undefined');

    const annual = formatSalary({ currency: 'USD', min: 140000, max: 264000, payPeriod: 'Annual' as unknown as 'year', disclosed: true }, 'en-US');
    expect(annual).toBe('$140,000 – $264,000/yr');
  });
  it('response rate is replies / total', () => { expect(responseRate(3, 10)).toBe(30); expect(responseRate(0, 0)).toBe(0); });
  it('scam labels', () => { expect(scamLabel(70)).toBe('High'); expect(scamLabel(40)).toBe('Medium'); expect(scamLabel(5)).toBe('Low'); });
});
