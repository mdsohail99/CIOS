import { describe, it, expect, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { InputRequestCard } from './input-request-card';
import type { AgentInputRequest } from '../../../lib/types';

function makeRequest(overrides: Partial<AgentInputRequest> = {}): AgentInputRequest {
  return {
    id: 'req-101',
    runId: 'run-1',
    applicationId: 'app-1',
    jobId: 'job-1',
    jobTitle: 'Staff Engineer',
    atsFamily: 'greenhouse',
    status: 'pending',
    questions: [
      {
        fieldKey: 'notice_period',
        label: 'Notice period',
        required: true,
        fieldType: 'text',
      },
      {
        fieldKey: 'referral_name',
        label: 'Referral name',
        required: false,
        fieldType: 'text',
      },
    ],
    ...overrides,
  };
}

describe('InputRequestCard', () => {
  it('omits blank optional (required: false) fields from the submitted payload', async () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const onCancel = vi.fn().mockResolvedValue(undefined);

    render(
      <InputRequestCard
        request={makeRequest()}
        onSubmit={onSubmit}
        onCancel={onCancel}
      />,
    );

    fireEvent.change(screen.getByLabelText(/Notice period/), {
      target: { value: '  4 weeks  ' },
    });
    // Leave optional field blank (whitespace-only must also be omitted).
    fireEvent.change(screen.getByLabelText(/Referral name/), {
      target: { value: '   ' },
    });

    fireEvent.click(screen.getByRole('button', { name: 'Submit & Resume' }));

    await waitFor(() =>
      expect(onSubmit).toHaveBeenCalledWith('req-101', { notice_period: '4 weeks' }, true),
    );
    const submittedAnswers = onSubmit.mock.calls[0][1] as Record<string, string>;
    expect('referral_name' in submittedAnswers).toBe(false);
  });

  it('requires non-empty answers when required is omitted (required !== false)', () => {
    const onSubmit = vi.fn().mockResolvedValue(undefined);
    const onCancel = vi.fn().mockResolvedValue(undefined);

    render(
      <InputRequestCard
        request={makeRequest({
          questions: [
            { fieldKey: 'work_auth', label: 'Work authorization', fieldType: 'text' },
          ],
        })}
        onSubmit={onSubmit}
        onCancel={onCancel}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Submit & Resume' }));

    expect(screen.getByRole('alert').textContent).toContain('Please answer all required questions');
    expect(onSubmit).not.toHaveBeenCalled();
  });

  it('renders <textarea> for fieldType="textarea" and <input type="number"> for fieldType="number"', () => {
    render(
      <InputRequestCard
        request={makeRequest({
          questions: [
            {
              fieldKey: 'cover_note',
              label: 'Why this role?',
              required: true,
              fieldType: 'textarea',
            },
            {
              fieldKey: 'expected_salary',
              label: 'Expected salary',
              required: false,
              fieldType: 'number',
            },
            {
              fieldKey: 'legacy_email',
              label: 'Contact email',
              required: false,
              inputType: 'email',
            },
          ],
        })}
        onSubmit={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    const textareaEl = screen.getByLabelText(/Why this role\?/);
    expect(textareaEl.tagName).toBe('TEXTAREA');

    const numberEl = screen.getByLabelText(/Expected salary/) as HTMLInputElement;
    expect(numberEl.tagName).toBe('INPUT');
    expect(numberEl.type).toBe('number');

    const emailEl = screen.getByLabelText(/Contact email/) as HTMLInputElement;
    expect(emailEl.tagName).toBe('INPUT');
    expect(emailEl.type).toBe('email');
  });

  it('falls back to inputType when fieldType is an empty string', () => {
    render(
      <InputRequestCard
        request={makeRequest({
          questions: [
            {
              fieldKey: 'alt_email',
              label: 'Alternate email',
              required: false,
              fieldType: '',
              inputType: 'email',
            },
          ],
        })}
        onSubmit={vi.fn()}
        onCancel={vi.fn()}
      />,
    );

    const emailEl = screen.getByLabelText(/Alternate email/) as HTMLInputElement;
    expect(emailEl.tagName).toBe('INPUT');
    expect(emailEl.type).toBe('email');
  });
});
