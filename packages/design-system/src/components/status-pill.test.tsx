import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { APPLICATION_STATUSES, type ApplicationStatus } from '@cios/shared-types';
import { STATUS_LABEL, StatusPill } from './status-pill';

const EXPECTED: Record<ApplicationStatus, string> = {
  draft: 'Draft',
  'pending-approval': 'Pending approval',
  'ready-to-submit': 'Ready to submit',
  'waiting-for-user': 'Waiting for you',
  'submission-unknown': 'Submission unconfirmed',
  applied: 'Applied',
  acknowledged: 'Acknowledged',
  shortlisted: 'Shortlisted',
  interview: 'Interview',
  offer: 'Offer',
  rejected: 'Rejected',
  withdrawn: 'Withdrawn',
  'no-response': 'No response',
  expired: 'Expired',
};

describe('StatusPill', () => {
  it('labels all 14 canonical statuses accurately', () => {
    expect(APPLICATION_STATUSES).toHaveLength(14);
    for (const status of APPLICATION_STATUSES) {
      const { unmount } = render(<StatusPill status={status} />);
      expect(screen.getByText(EXPECTED[status])).toBeInTheDocument();
      expect(STATUS_LABEL[status]).toBe(EXPECTED[status]);
      unmount();
    }
  });
});
