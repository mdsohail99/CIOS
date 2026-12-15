import { useId, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import type { AutomationRule, AutomationRuleType } from '../../../lib/types';

export const AUTOMATION_RULE_TYPES: AutomationRuleType[] = [
  'block_company',
  'block_keyword',
  'require_keyword',
  'min_salary',
  'auto_approve_company',
];

export function RulesPanel() {
  const { t } = useTranslation();
  const qc = useQueryClient();

  const headingId = useId();
  const nameId = useId();
  const typeId = useId();
  const valueId = useId();

  const [name, setName] = useState('');
  const [ruleType, setRuleType] = useState<AutomationRuleType>('block_company');
  const [value, setValue] = useState('');
  const [statusMsg, setStatusMsg] = useState('');
  const [errorMsg, setErrorMsg] = useState('');

  const canLoad = typeof api.listRules === 'function';

  const rulesQ = useQuery({
    queryKey: ['automation-rules'],
    queryFn: () => api.listRules(),
    retry: false,
    enabled: canLoad,
  });

  const createMut = useMutation({
    mutationFn: () =>
      api.createRule({
        name: name.trim(),
        ruleType,
        value: value.trim(),
        enabled: true,
      }),
    onMutate: () => {
      setErrorMsg('');
      setStatusMsg('');
    },
    onSuccess: () => {
      setName('');
      setValue('');
      setRuleType('block_company');
      setStatusMsg(t('rules.created'));
      void qc.invalidateQueries({ queryKey: ['automation-rules'] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('rules.createFailed'));
    },
  });

  const toggleMut = useMutation({
    mutationFn: (rule: AutomationRule) => api.updateRule(rule.id, { enabled: !rule.enabled }),
    onMutate: () => {
      setErrorMsg('');
      setStatusMsg('');
    },
    onSuccess: () => {
      setStatusMsg(t('rules.updated'));
      void qc.invalidateQueries({ queryKey: ['automation-rules'] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('rules.updateFailed'));
    },
  });

  const deleteMut = useMutation({
    mutationFn: (ruleId: string) => api.deleteRule(ruleId),
    onMutate: () => {
      setErrorMsg('');
      setStatusMsg('');
    },
    onSuccess: () => {
      setStatusMsg(t('rules.deleted'));
      void qc.invalidateQueries({ queryKey: ['automation-rules'] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('rules.deleteFailed'));
    },
  });

  function handleSubmit(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || !value.trim()) {
      setErrorMsg(t('rules.enterBothError'));
      return;
    }
    createMut.mutate();
  }

  const rules = rulesQ.data ?? [];

  return (
    <section className="card mt-6 p-5" aria-labelledby={headingId} data-testid="rules-panel">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <h2 id={headingId} className="text-lg font-semibold text-ink">
            {t('rules.heading')}
          </h2>
          <p className="mt-1 text-sm text-muted">{t('rules.intro')}</p>
        </div>
        <span
          className="inline-flex shrink-0 items-center rounded border px-2.5 py-0.5 text-xs font-semibold tabular-nums"
          style={{
            background: 'var(--color-surface-muted)',
            color: 'var(--color-ink)',
            borderColor: 'var(--color-border)',
          }}
        >
          {t('rules.count', { count: rules.length })}
        </span>
      </div>

      <form
        onSubmit={handleSubmit}
        className="mt-4 space-y-3 rounded-lg border border-border p-4"
        style={{ background: 'var(--color-surface-muted)' }}
      >
        <h3 className="text-sm font-semibold text-ink">{t('rules.addHeading')}</h3>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
          <div className="min-w-0">
            <label htmlFor={nameId} className="block text-sm font-semibold text-ink">
              {t('rules.nameLabel')}
            </label>
            <input
              id={nameId}
              type="text"
              className="input mt-1 min-h-touch w-full"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t('rules.namePlaceholder')}
              disabled={createMut.isPending}
            />
          </div>
          <div className="min-w-0">
            <label htmlFor={typeId} className="block text-sm font-semibold text-ink">
              {t('rules.typeLabel')}
            </label>
            <select
              id={typeId}
              className="input mt-1 min-h-touch w-full"
              value={ruleType}
              onChange={(e) => setRuleType(e.target.value as AutomationRuleType)}
              disabled={createMut.isPending}
            >
              {AUTOMATION_RULE_TYPES.map((rt) => (
                <option key={rt} value={rt}>
                  {t(`rules.types.${rt}`)}
                </option>
              ))}
            </select>
          </div>
          <div className="min-w-0">
            <label htmlFor={valueId} className="block text-sm font-semibold text-ink">
              {t('rules.valueLabel')}
            </label>
            <input
              id={valueId}
              type="text"
              className="input mt-1 min-h-touch w-full"
              value={value}
              onChange={(e) => setValue(e.target.value)}
              placeholder={t('rules.valuePlaceholder')}
              disabled={createMut.isPending}
            />
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="submit"
            className="btn-primary min-h-touch w-full sm:w-auto"
            disabled={createMut.isPending}
          >
            {createMut.isPending ? t('rules.adding') : t('rules.addButton')}
          </button>
          {statusMsg && (
            <p role="status" className="text-sm font-semibold" style={{ color: 'var(--color-success)' }}>
              {statusMsg}
            </p>
          )}
        </div>
        {errorMsg && (
          <p
            role="alert"
            className="rounded border px-3 py-2 text-sm font-semibold break-words"
            style={{
              background: 'var(--color-error-bg)',
              color: 'var(--color-error)',
              borderColor: 'var(--color-border)',
            }}
          >
            {errorMsg}
          </p>
        )}
      </form>

      {rulesQ.isPending && canLoad ? (
        <p role="status" className="mt-4 text-sm text-muted">
          {t('rules.loading')}
        </p>
      ) : rulesQ.isError ? (
        <p role="alert" className="mt-4 text-sm font-semibold" style={{ color: 'var(--color-error)' }}>
          {rulesQ.error instanceof ApiError ? rulesQ.error.message : t('rules.loadFailed')}
        </p>
      ) : rules.length === 0 ? (
        <p className="mt-4 text-sm text-muted">{t('rules.empty')}</p>
      ) : (
        <ul className="mt-4 space-y-3" aria-label={t('rules.listAria')}>
          {rules.map((rule) => (
            <li
              key={rule.id}
              data-rule-id={rule.id}
              className="flex flex-col gap-3 rounded-lg border border-border p-4 sm:flex-row sm:items-center sm:justify-between"
            >
              <div className="min-w-0 flex-1 space-y-1">
                <div className="flex flex-wrap items-center gap-2">
                  <p className="font-semibold text-ink break-words">{rule.name}</p>
                  <span
                    className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold"
                    style={{
                      background: 'var(--color-surface-muted)',
                      color: 'var(--color-ink)',
                      borderColor: 'var(--color-border)',
                    }}
                  >
                    {t(`rules.types.${rule.ruleType}`)}
                  </span>
                </div>
                <p className="text-sm text-muted break-words">{rule.value}</p>
              </div>
              <div className="flex shrink-0 flex-wrap items-center gap-2">
                <button
                  type="button"
                  className={`inline-flex min-h-[36px] items-center gap-2 rounded-full border px-3 py-1 text-xs font-semibold transition-colors ${
                    rule.enabled
                      ? 'border-primary-border bg-primary-subtle text-ink'
                      : 'border-border bg-surface-muted text-muted'
                  }`}
                  aria-pressed={rule.enabled}
                  aria-label={t('rules.toggleAria', { name: rule.name })}
                  disabled={toggleMut.isPending}
                  onClick={() => toggleMut.mutate(rule)}
                >
                  <span
                    aria-hidden="true"
                    className="inline-block h-2.5 w-2.5 rounded-full"
                    style={{ background: rule.enabled ? 'var(--color-success)' : 'var(--color-muted)' }}
                  />
                  <span>{rule.enabled ? t('common.on') : t('common.off')}</span>
                </button>
                <button
                  type="button"
                  className="btn-danger min-h-touch text-xs"
                  disabled={deleteMut.isPending}
                  aria-label={t('rules.deleteAria', { name: rule.name })}
                  onClick={() => deleteMut.mutate(rule.id)}
                >
                  {t('common.delete')}
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
