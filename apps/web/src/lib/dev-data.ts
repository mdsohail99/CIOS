// DEV-ONLY seed data. Gate: VITE_USE_MOCK_DATA=true AND import.meta.env.DEV.
// Production builds NEVER ship dev example jobs: with the flag off (the default)
// every page calls the real API and shows an empty / backend-offline state instead.
// Real data comes from the backend Job Search service (spec §1, §6).
// This file is never imported by any rendered UI string — no user-visible text
// lives here, and the flag is off in every production build.
import type { Job } from './types';
export const USE_DEV_DATA = import.meta.env.DEV && import.meta.env.VITE_USE_MOCK_DATA === 'true';
export const DEV_JOBS: Job[] = USE_DEV_DATA ? [
  {
    id: '00000000-0000-4000-8000-000000000001', source: 'greenhouse', externalId: 'dev-1',
    contentHash: 'devhash1', title: 'Senior Software Engineer', company: 'Example Health',
    location: 'Perth, WA', remote: true, jobType: 'full-time',
    salary: { currency: 'AUD', min: 140000, max: 170000, payPeriod: 'year', disclosed: true },
    description: 'Dev-only example job. Not shipped in production.',
    requiredSkills: ['TypeScript', 'React', 'Node.js'], matchScore: 82,
    matchReasons: ['TypeScript', 'React'], scamSignals: [], scamScore: 5, scamOverride: false,
    duplicateOfJobId: null, postedAt: new Date().toISOString(), fetchedAt: new Date().toISOString(),
    createdAt: new Date().toISOString(), updatedAt: new Date().toISOString(),
  },
] : [];
