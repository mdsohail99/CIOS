// Job card location line: "Remote" appears once, never twice.
import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { JobCard } from './job-card';
import type { Job } from '../../../lib/types';

function job(over: Partial<Job>): Job {
  return {
    id: 'job-1', source: 'linkedin', externalId: 'ext-1', contentHash: 'h1',
    title: 'Software Engineer', company: 'Acme Pty Ltd', location: 'Sydney, NSW', remote: false,
    jobType: 'full-time', salary: { currency: 'AUD', min: 120000, max: 140000, payPeriod: 'year', disclosed: true },
    description: 'Build things.', requiredSkills: ['TypeScript'], matchScore: 80,
    matchReasons: ['TypeScript'], scamSignals: [], scamScore: 5, scamOverride: false,
    duplicateOfJobId: null, postedAt: new Date().toISOString(),
    fetchedAt: new Date().toISOString(), createdAt: new Date().toISOString(),
    updatedAt: new Date().toISOString(), ...over,
  };
}

function renderCard(j: Job) {
  return render(<MemoryRouter><JobCard job={j} /></MemoryRouter>);
}

describe('JobCard location', () => {
  it('shows Remote once when the location already says Remote', () => {
    renderCard(job({ location: 'Remote — worldwide', remote: true }));
    const line = screen.getByText('Acme Pty Ltd · Remote — worldwide');
    expect(line).toBeTruthy();
    expect(line.textContent).not.toMatch(/Remote.*Remote/);
  });

  it('adds Remote once when the job is remote and the location is a city', () => {
    renderCard(job({ location: 'Sydney, NSW', remote: true }));
    expect(screen.getByText('Acme Pty Ltd · Sydney, NSW · Remote')).toBeTruthy();
  });

  it('shows no Remote for an onsite job', () => {
    renderCard(job({ location: 'Sydney, NSW', remote: false }));
    expect(screen.getByText('Acme Pty Ltd · Sydney, NSW')).toBeTruthy();
    expect(document.body.textContent).not.toContain('Remote');
  });
});

describe('JobCard language badge', () => {
  it('renders uppercase ISO language pill when job.language is present', () => {
    renderCard(job({ language: 'de' }));
    const badge = screen.getByTestId('job-language-badge');
    expect(badge).toHaveTextContent('DE');
  });

  it('omits the language pill when job.language is absent or blank', () => {
    const { rerender } = render(<MemoryRouter><JobCard job={job({ language: null })} /></MemoryRouter>);
    expect(screen.queryByTestId('job-language-badge')).toBeNull();
    rerender(<MemoryRouter><JobCard job={job({ language: '  ' })} /></MemoryRouter>);
    expect(screen.queryByTestId('job-language-badge')).toBeNull();
  });
});

describe('JobCard quality signals & override', () => {
  it('renders expired posting state and new quality signals', () => {
    renderCard(job({
      qualityStatus: 'expired',
      scamSignals: ['expired-posting', 'ghost-job', 'visa-mismatch', 'repost-spam', 'boilerplate-description'],
      scamScore: 75,
    }));
    expect(screen.getByText(/Expired posting — tap to see why/)).toBeTruthy();
    expect(screen.getByText('Expired posting')).toBeTruthy();
    expect(screen.getByText('Ghost job')).toBeTruthy();
    expect(screen.getByText('Visa mismatch')).toBeTruthy();
    expect(screen.getByText('Repost / ghost listing')).toBeTruthy();
    expect(screen.getByText('Boilerplate description')).toBeTruthy();
  });

  it('renders Flagged for ghost-job even when score is low', () => {
    renderCard(job({ scamSignals: ['ghost-job'], scamScore: 20 }));
    expect(screen.getByText(/Flagged — tap to see why/)).toBeTruthy();
    expect(screen.getByText('Ghost job')).toBeTruthy();
  });

  it('renders Verified legitimate (overridden) when scamOverride is true', () => {
    renderCard(job({ scamSignals: ['repost-spam'], scamScore: 40, scamOverride: true }));
    expect(screen.getByText('Verified legitimate (overridden)')).toBeTruthy();
  });
});
