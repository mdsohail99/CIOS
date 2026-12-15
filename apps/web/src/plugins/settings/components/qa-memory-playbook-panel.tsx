import { useId, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import { useAppStore } from '../../../store/app-store';
import type { AgentPlaybookRule, QaMemoryEntry } from '../../../lib/types';

export const QA_FIELD_CATEGORIES = [
  { value: 'general', label: 'General' },
  { value: 'notice', label: 'Notice period' },
  { value: 'salary', label: 'Salary expectations' },
  { value: 'visa', label: 'Visa / sponsorship' },
  { value: 'relocation', label: 'Relocation' },
  { value: 'authorization', label: 'Work authorization' },
] as const;

function formatPlaybookSummary(payload: Record<string, unknown>): string {
  const entries = Object.entries(payload).filter(([, v]) => v !== null && v !== undefined && String(v).trim() !== '');
  if (entries.length === 0) return 'No rule details recorded.';
  return entries
    .slice(0, 4)
    .map(([k, v]) => {
      const rendered = typeof v === 'object' ? JSON.stringify(v) : String(v);
      return `${k}: ${rendered}`;
    })
    .join(' · ');
}

export interface QaMemoryPlaybookPanelProps {
  profileId?: string;
}

export function QaMemoryPlaybookPanel({ profileId }: QaMemoryPlaybookPanelProps) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const storeProfile = useAppStore((s) => s.activeProfile);
  const effectiveProfileId = profileId ?? storeProfile?.id ?? undefined;

  const qaHeadingId = useId();
  const playbooksHeadingId = useId();
  const questionInputId = useId();
  const categorySelectId = useId();
  const answerInputId = useId();

  const [questionText, setQuestionText] = useState('');
  const [answerText, setAnswerText] = useState('');
  const [fieldCategory, setFieldCategory] = useState<string>('general');
  const [qaError, setQaError] = useState('');
  const [qaStatus, setQaStatus] = useState('');

  const [editingId, setEditingId] = useState<string | null>(null);
  const [editAnswer, setEditAnswer] = useState('');
  const [editCategory, setEditCategory] = useState('general');

  const [playbookError, setPlaybookError] = useState('');
  const [playbookStatus, setPlaybookStatus] = useState('');

  const canLoadQa = typeof api.listQaMemories === 'function';
  const canLoadPlaybooks = typeof api.listPlaybooks === 'function';

  const qaQuery = useQuery({
    queryKey: ['agent-qa-memory', effectiveProfileId ?? 'all'],
    queryFn: () => api.listQaMemories(effectiveProfileId),
    retry: false,
    enabled: canLoadQa,
  });

  const playbooksQuery = useQuery({
    queryKey: ['agent-playbooks', effectiveProfileId ?? 'all'],
    queryFn: () => api.listPlaybooks(effectiveProfileId),
    retry: false,
    enabled: canLoadPlaybooks,
  });

  const createQaMut = useMutation({
    mutationFn: () =>
      api.createQaMemory({
        questionText: questionText.trim(),
        answerText: answerText.trim(),
        fieldCategory,
        ...(effectiveProfileId ? { profileId: effectiveProfileId } : {}),
      }),
    onMutate: () => {
      setQaError('');
      setQaStatus('');
    },
    onSuccess: () => {
      setQuestionText('');
      setAnswerText('');
      setFieldCategory('general');
      setQaStatus(t('settings.qaMemory.savedAnswer'));
      void qc.invalidateQueries({ queryKey: ['agent-qa-memory'] });
    },
    onError: (err) => {
      setQaError(err instanceof ApiError ? err.message : t('settings.qaMemory.saveFailed'));
    },
  });

  const updateQaMut = useMutation({
    mutationFn: ({ id, answer, category }: { id: string; answer: string; category: string }) =>
      api.updateQaMemory(id, { answerText: answer.trim(), fieldCategory: category }),
    onMutate: () => {
      setQaError('');
      setQaStatus('');
    },
    onSuccess: () => {
      setEditingId(null);
      setQaStatus(t('settings.qaMemory.updatedAnswer'));
      void qc.invalidateQueries({ queryKey: ['agent-qa-memory'] });
    },
    onError: (err) => {
      setQaError(err instanceof ApiError ? err.message : t('settings.qaMemory.updateFailed'));
    },
  });

  const deleteQaMut = useMutation({
    mutationFn: (memoryId: string) => api.deleteQaMemory(memoryId),
    onMutate: () => {
      setQaError('');
      setQaStatus('');
    },
    onSuccess: () => {
      setQaStatus(t('settings.qaMemory.deletedAnswer'));
      void qc.invalidateQueries({ queryKey: ['agent-qa-memory'] });
    },
    onError: (err) => {
      setQaError(err instanceof ApiError ? err.message : t('settings.qaMemory.deleteFailed'));
    },
  });

  const deletePlaybookMut = useMutation({
    mutationFn: (ruleId: string) => api.deletePlaybook(ruleId),
    onMutate: () => {
      setPlaybookError('');
      setPlaybookStatus('');
    },
    onSuccess: () => {
      setPlaybookStatus(t('settings.qaMemory.removedPlaybook'));
      void qc.invalidateQueries({ queryKey: ['agent-playbooks'] });
    },
    onError: (err) => {
      setPlaybookError(err instanceof ApiError ? err.message : t('settings.qaMemory.removePlaybookFailed'));
    },
  });

  function handleAddSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!questionText.trim() || !answerText.trim()) {
      setQaError(t('settings.qaMemory.enterBothError'));
      return;
    }
    createQaMut.mutate();
  }

  function startEditing(entry: QaMemoryEntry) {
    setQaError('');
    setQaStatus('');
    setEditingId(entry.id);
    setEditAnswer(entry.answerText);
    setEditCategory(entry.fieldCategory || 'general');
  }

  const memories = qaQuery.data ?? [];
  const playbooks = playbooksQuery.data ?? [];

  return (
    <div className="mt-6 space-y-6" data-testid="qa-memory-playbook-panel">
      <section className="card p-5" aria-labelledby={qaHeadingId}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0">
            <h2 id={qaHeadingId} className="text-lg font-semibold text-ink">
              {t('settings.qaMemory.qaHeading')}
            </h2>
            <p className="mt-1 text-sm text-muted">
              {t('settings.qaMemory.qaIntro')}
            </p>
          </div>
          <span
            className="inline-flex items-center rounded border px-2.5 py-0.5 text-xs font-semibold tabular-nums shrink-0"
            style={{ background: 'var(--color-surface-muted)', color: 'var(--color-ink)', borderColor: 'var(--color-border)' }}
          >
            {t('settings.qaMemory.entryCount', { count: memories.length })}
          </span>
        </div>

        <form onSubmit={handleAddSubmit} className="mt-4 rounded-lg border border-border p-4 space-y-3" style={{ background: 'var(--color-surface-muted)' }}>
          <h3 className="text-sm font-semibold text-ink">{t('settings.qaMemory.addAnswerHeading')}</h3>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="min-w-0">
              <label htmlFor={questionInputId} className="block text-sm font-semibold text-ink">
                {t('settings.qaMemory.questionLabel')}
              </label>
              <input
                id={questionInputId}
                type="text"
                className="input mt-1 min-h-touch w-full"
                value={questionText}
                onChange={(e) => setQuestionText(e.target.value)}
                placeholder={t('settings.qaMemory.questionPlaceholder')}
                disabled={createQaMut.isPending}
              />
            </div>
            <div className="min-w-0">
              <label htmlFor={categorySelectId} className="block text-sm font-semibold text-ink">
                {t('settings.qaMemory.categoryLabel')}
              </label>
              <select
                id={categorySelectId}
                className="input mt-1 min-h-touch w-full"
                value={fieldCategory}
                onChange={(e) => setFieldCategory(e.target.value)}
                disabled={createQaMut.isPending}
              >
                {QA_FIELD_CATEGORIES.map((c) => (
                  <option key={c.value} value={c.value}>
                    {t(`settings.qaMemory.categories.${c.value}`, { defaultValue: c.label })}
                  </option>
                ))}
              </select>
            </div>
          </div>
          <div>
            <label htmlFor={answerInputId} className="block text-sm font-semibold text-ink">
              {t('settings.qaMemory.answerLabel')}
            </label>
            <input
              id={answerInputId}
              type="text"
              className="input mt-1 min-h-touch w-full"
              value={answerText}
              onChange={(e) => setAnswerText(e.target.value)}
              placeholder={t('settings.qaMemory.answerPlaceholder')}
              disabled={createQaMut.isPending}
            />
          </div>
          <div className="flex flex-wrap items-center gap-3">
            <button
              type="submit"
              className="btn-primary min-h-touch w-full sm:w-auto"
              disabled={createQaMut.isPending}
            >
              {createQaMut.isPending ? t('common.saving') : t('settings.qaMemory.saveAnswer')}
            </button>
            {qaStatus && (
              <p role="status" className="text-sm font-semibold" style={{ color: 'var(--color-success)' }}>
                {qaStatus}
              </p>
            )}
          </div>
          {qaError && (
            <p
              role="alert"
              className="rounded border px-3 py-2 text-sm font-semibold break-words"
              style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)', borderColor: 'var(--color-border)' }}
            >
              {qaError}
            </p>
          )}
        </form>

        {qaQuery.isPending && canLoadQa ? (
          <p role="status" className="mt-4 text-sm text-muted">{t('settings.qaMemory.loadingQa')}</p>
        ) : qaQuery.isError ? (
          <p role="alert" className="mt-4 text-sm font-semibold" style={{ color: 'var(--color-error)' }}>
            {qaQuery.error instanceof ApiError ? qaQuery.error.message : t('settings.qaMemory.loadQaFailed')}
          </p>
        ) : memories.length === 0 ? (
          <p className="mt-4 text-sm text-muted">
            {t('settings.qaMemory.emptyQa')}
          </p>
        ) : (
          <ul className="mt-4 space-y-3" aria-label={t('settings.qaMemory.savedQaAria')}>
            {memories.map((entry) => {
              const isEditing = editingId === entry.id;
              return (
                <li
                  key={entry.id}
                  data-qa-id={entry.id}
                  className="rounded-lg border border-border p-4 space-y-2"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0 flex-1">
                      <p className="font-semibold text-ink break-words">{entry.questionText}</p>
                      <div className="mt-1.5 flex flex-wrap items-center gap-2">
                        <span
                          className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold"
                          style={{ background: 'var(--color-surface-muted)', color: 'var(--color-ink)', borderColor: 'var(--color-border)' }}
                        >
                          {entry.fieldCategory}
                        </span>
                        <span
                          className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold"
                          style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)', borderColor: 'var(--color-primary-border)' }}
                        >
                          {entry.source}
                        </span>
                        <span className="text-xs text-muted tabular-nums">
                          {t('settings.qaMemory.usedCount', { count: entry.useCount })}
                        </span>
                      </div>
                    </div>
                    {!isEditing && (
                      <div className="flex flex-wrap items-center gap-2 shrink-0">
                        <button
                          type="button"
                          className="btn-secondary min-h-touch text-xs"
                          onClick={() => startEditing(entry)}
                        >
                          {t('common.edit')}
                        </button>
                        <button
                          type="button"
                          className="btn-danger min-h-touch text-xs"
                          disabled={deleteQaMut.isPending}
                          onClick={() => deleteQaMut.mutate(entry.id)}
                          aria-label={t('settings.qaMemory.deleteAnswerAria', { question: entry.questionText })}
                        >
                          {t('common.delete')}
                        </button>
                      </div>
                    )}
                  </div>

                  {isEditing ? (
                    <div className="mt-2 space-y-2 border-t border-border pt-3">
                      <div className="grid grid-cols-1 gap-2 sm:grid-cols-[1fr_180px]">
                        <input
                          type="text"
                          className="input min-h-touch w-full"
                          aria-label={t('settings.qaMemory.editAnswerAria', { question: entry.questionText })}
                          value={editAnswer}
                          onChange={(e) => setEditAnswer(e.target.value)}
                          disabled={updateQaMut.isPending}
                        />
                        <select
                          className="input min-h-touch w-full"
                          aria-label={t('settings.qaMemory.editCategoryAria', { question: entry.questionText })}
                          value={editCategory}
                          onChange={(e) => setEditCategory(e.target.value)}
                          disabled={updateQaMut.isPending}
                        >
                          {QA_FIELD_CATEGORIES.map((c) => (
                            <option key={c.value} value={c.value}>
                              {t(`settings.qaMemory.categories.${c.value}`, { defaultValue: c.label })}
                            </option>
                          ))}
                        </select>
                      </div>
                      <div className="flex flex-wrap gap-2">
                        <button
                          type="button"
                          className="btn-primary min-h-touch text-xs"
                          disabled={updateQaMut.isPending || !editAnswer.trim()}
                          onClick={() =>
                            updateQaMut.mutate({
                              id: entry.id,
                              answer: editAnswer,
                              category: editCategory,
                            })
                          }
                        >
                          {updateQaMut.isPending ? t('common.saving') : t('common.save')}
                        </button>
                        <button
                          type="button"
                          className="btn-secondary min-h-touch text-xs"
                          disabled={updateQaMut.isPending}
                          onClick={() => setEditingId(null)}
                        >
                          {t('common.cancel')}
                        </button>
                      </div>
                    </div>
                  ) : (
                    <p className="text-sm text-body break-words">{entry.answerText}</p>
                  )}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section className="card p-5" aria-labelledby={playbooksHeadingId}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="min-w-0">
            <h2 id={playbooksHeadingId} className="text-lg font-semibold text-ink">
              {t('settings.qaMemory.playbooksHeading')}
            </h2>
            <p className="mt-1 text-sm text-muted">
              {t('settings.qaMemory.playbooksIntro')}
            </p>
          </div>
          <span
            className="inline-flex items-center rounded border px-2.5 py-0.5 text-xs font-semibold tabular-nums shrink-0"
            style={{ background: 'var(--color-surface-muted)', color: 'var(--color-ink)', borderColor: 'var(--color-border)' }}
          >
            {t('settings.qaMemory.patternCount', { count: playbooks.length })}
          </span>
        </div>

        {playbookStatus && (
          <p role="status" className="mt-3 text-sm font-semibold" style={{ color: 'var(--color-success)' }}>
            {playbookStatus}
          </p>
        )}
        {playbookError && (
          <p
            role="alert"
            className="mt-3 rounded border px-3 py-2 text-sm font-semibold break-words"
            style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)', borderColor: 'var(--color-border)' }}
          >
            {playbookError}
          </p>
        )}

        {playbooksQuery.isPending && canLoadPlaybooks ? (
          <p role="status" className="mt-4 text-sm text-muted">{t('settings.qaMemory.loadingPlaybooks')}</p>
        ) : playbooksQuery.isError ? (
          <p role="alert" className="mt-4 text-sm font-semibold" style={{ color: 'var(--color-error)' }}>
            {playbooksQuery.error instanceof ApiError ? playbooksQuery.error.message : t('settings.qaMemory.loadPlaybooksFailed')}
          </p>
        ) : playbooks.length === 0 ? (
          <p className="mt-4 text-sm text-muted">
            {t('settings.qaMemory.emptyPlaybooks')}
          </p>
        ) : (
          <ul className="mt-4 space-y-3" aria-label={t('settings.qaMemory.playbooksAria')}>
            {playbooks.map((rule: AgentPlaybookRule) => (
              <li
                key={rule.id}
                data-playbook-id={rule.id}
                className="rounded-lg border border-border p-4 flex flex-col gap-3 sm:flex-row sm:items-start sm:justify-between"
              >
                <div className="min-w-0 flex-1 space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold uppercase"
                      style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)', borderColor: 'var(--color-primary-border)' }}
                    >
                      {rule.atsFamily}
                    </span>
                    <span className="font-semibold text-ink break-words">{rule.domainPattern}</span>
                    <span className="text-xs text-muted break-words">{rule.ruleKey}</span>
                  </div>
                  <p className="text-sm text-body break-words">
                    {formatPlaybookSummary(rule.rulePayload) || t('settings.qaMemory.noRuleDetails')}
                  </p>
                  <div className="flex flex-wrap items-center gap-3 text-xs text-muted tabular-nums">
                    <span>{t('settings.qaMemory.winsFailures', { wins: rule.wins, failures: rule.failures })}</span>
                    {rule.lastOutcome && (
                      <span
                        className="inline-flex items-center rounded border px-2 py-0.5 font-semibold"
                        style={{ background: 'var(--color-surface-muted)', color: 'var(--color-ink)', borderColor: 'var(--color-border)' }}
                      >
                        {t('settings.qaMemory.lastOutcome', { outcome: rule.lastOutcome })}
                      </span>
                    )}
                  </div>
                </div>
                <button
                  type="button"
                  className="btn-danger min-h-touch text-xs shrink-0 self-start"
                  disabled={deletePlaybookMut.isPending}
                  onClick={() => deletePlaybookMut.mutate(rule.id)}
                  aria-label={t('settings.qaMemory.deletePlaybookAria', { domain: rule.domainPattern, key: rule.ruleKey })}
                >
                  {t('common.delete')}
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}
