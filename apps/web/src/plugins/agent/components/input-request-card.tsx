import { useId, useState } from 'react';
import { useTranslation } from 'react-i18next';
import type { AgentInputQuestion, AgentInputRequest } from '../../../lib/types';

export interface InputRequestCardProps {
  request: AgentInputRequest;
  onSubmit: (
    requestId: string,
    answers: Record<string, string>,
    saveToMemory: boolean,
  ) => Promise<void> | void;
  onCancel: (requestId: string) => Promise<void> | void;
  disabled?: boolean;
}

const ALLOWED_INPUT_TYPES = new Set(['text', 'number', 'email', 'tel', 'url', 'date']);

function resolveInputType(inputType?: string): string {
  const normalized = (inputType || 'text').toLowerCase();
  return ALLOWED_INPUT_TYPES.has(normalized) ? normalized : 'text';
}

function buildInitialAnswers(request: AgentInputRequest): Record<string, string> {
  const initial: Record<string, string> = {};
  for (const q of request.questions) {
    initial[q.fieldKey] = request.answers?.[q.fieldKey] ?? '';
  }
  return initial;
}

export function InputRequestCard({
  request,
  onSubmit,
  onCancel,
  disabled = false,
}: InputRequestCardProps) {
  const { t } = useTranslation();
  const baseId = useId();
  const [answers, setAnswers] = useState<Record<string, string>>(() => buildInitialAnswers(request));
  const [saveToMemory, setSaveToMemory] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [cancelling, setCancelling] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const isBusy = disabled || submitting || cancelling;
  const title = request.jobTitle?.trim() || t('agent.inputRequest.defaultTitle');

  function updateAnswer(fieldKey: string, value: string) {
    setAnswers((prev) => ({ ...prev, [fieldKey]: value }));
    if (error) setError(null);
  }

  async function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (isBusy) return;

    const missingRequired = request.questions.some(
      (q) => q.required !== false && !(answers[q.fieldKey] ?? '').trim(),
    );
    if (missingRequired) {
      setError(t('agent.inputRequest.requiredError'));
      return;
    }

    const trimmedAnswers: Record<string, string> = {};
    for (const q of request.questions) {
      const trimmed = (answers[q.fieldKey] ?? '').trim();
      if (!trimmed && q.required === false) continue;
      trimmedAnswers[q.fieldKey] = trimmed;
    }

    setSubmitting(true);
    setError(null);
    try {
      await onSubmit(request.id, trimmedAnswers, saveToMemory);
    } catch (err) {
      setError(err instanceof Error && err.message ? err.message : t('agent.inputRequest.submitError'));
    } finally {
      setSubmitting(false);
    }
  }

  async function handleCancel() {
    if (isBusy) return;
    setCancelling(true);
    setError(null);
    try {
      await onCancel(request.id);
    } catch (err) {
      setError(err instanceof Error && err.message ? err.message : t('agent.inputRequest.cancelError'));
    } finally {
      setCancelling(false);
    }
  }

  function renderField(question: AgentInputQuestion, index: number) {
    const fieldId = `${baseId}-q-${index}`;
    const value = answers[question.fieldKey] ?? '';
    const isRequired = question.required !== false;
    const rawType = (question.fieldType || question.inputType || 'text').toLowerCase();
    const hasOptions = Array.isArray(question.options) && question.options.length > 0;
    const isSelect = hasOptions || rawType === 'select';
    const isTextarea = rawType === 'textarea';

    return (
      <div key={question.fieldKey} className="space-y-1">
        <label htmlFor={fieldId} className="block text-xs font-medium text-ink">
          <span>{question.label}</span>
          {isRequired && (
            <span
              className="ms-1 font-semibold"
              style={{ color: 'var(--color-warning)' }}
              aria-label={t('agent.inputRequest.requiredBadge')}
            >
              *
            </span>
          )}
        </label>
        {isSelect ? (
          <select
            id={fieldId}
            className="input h-9 w-full py-1 text-xs"
            value={value}
            required={isRequired}
            disabled={isBusy}
            onChange={(e) => updateAnswer(question.fieldKey, e.target.value)}
          >
            <option value="">{t('agent.inputRequest.selectPlaceholder')}</option>
            {(question.options ?? []).map((opt) => (
              <option key={opt} value={opt}>
                {opt}
              </option>
            ))}
          </select>
        ) : isTextarea ? (
          <textarea
            id={fieldId}
            rows={2}
            className="input w-full py-1.5 text-xs"
            value={value}
            required={isRequired}
            disabled={isBusy}
            placeholder={t('agent.inputRequest.answerPlaceholder')}
            onChange={(e) => updateAnswer(question.fieldKey, e.target.value)}
          />
        ) : (
          <input
            id={fieldId}
            type={resolveInputType(rawType)}
            className="input h-9 w-full py-1 text-xs"
            value={value}
            required={isRequired}
            disabled={isBusy}
            placeholder={t('agent.inputRequest.answerPlaceholder')}
            onChange={(e) => updateAnswer(question.fieldKey, e.target.value)}
          />
        )}
      </div>
    );
  }

  return (
    <section
      aria-label={t('agent.inputRequest.cardAria', { title })}
      data-testid={`input-request-card-${request.id}`}
      className="rounded-lg border p-3 text-xs"
      style={{
        background: 'var(--color-surface)',
        borderColor: 'var(--color-border)',
      }}
    >
      <div className="flex flex-wrap items-center justify-between gap-1.5">
        <span
          className="inline-flex items-center rounded px-2 py-0.5 text-[11px] font-semibold"
          style={{
            background: 'var(--color-warning-bg)',
            color: 'var(--color-warning)',
          }}
        >
          {t('agent.inputRequest.badge')}
        </span>
        {request.atsFamily && (
          <span
            className="inline-flex items-center rounded border border-border px-1.5 py-0.5 text-[11px] font-medium text-ink"
            style={{ background: 'var(--color-surface-muted)' }}
          >
            {request.atsFamily}
          </span>
        )}
      </div>

      <h3 className="mt-1.5 text-sm font-semibold text-ink">{title}</h3>
      <p className="mt-0.5 text-xs text-muted">{t('agent.inputRequest.subtitle')}</p>

      <form onSubmit={(e) => void handleSubmit(e)} noValidate className="mt-2.5 space-y-2.5">
        {request.questions.map((question, index) => renderField(question, index))}

        <label
          htmlFor={`${baseId}-save-memory`}
          className="flex cursor-pointer items-center gap-2 pt-0.5 text-xs text-ink"
        >
          <input
            id={`${baseId}-save-memory`}
            type="checkbox"
            checked={saveToMemory}
            disabled={isBusy}
            onChange={(e) => setSaveToMemory(e.target.checked)}
          />
          <span>{t('agent.inputRequest.saveToMemory')}</span>
        </label>

        {error && (
          <p role="alert" className="text-xs font-medium" style={{ color: 'var(--color-error)' }}>
            {error}
          </p>
        )}

        <div className="flex flex-wrap items-center gap-2 pt-0.5">
          <button
            type="submit"
            className="btn-primary flex-1 px-3 py-1.5 text-xs"
            style={{ minHeight: '34px' }}
            disabled={isBusy}
          >
            {submitting
              ? t('agent.inputRequest.submitting')
              : t('agent.inputRequest.submitAndResume')}
          </button>
          <button
            type="button"
            className="btn-ghost px-3 py-1.5 text-xs"
            style={{ minHeight: '34px' }}
            disabled={isBusy}
            onClick={() => void handleCancel()}
          >
            {cancelling
              ? t('agent.inputRequest.cancelling')
              : t('agent.inputRequest.skipCancel')}
          </button>
        </div>
      </form>
    </section>
  );
}
