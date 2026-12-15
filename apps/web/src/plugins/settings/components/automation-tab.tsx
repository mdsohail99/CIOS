import { useTranslation } from 'react-i18next';
import type { ProfileSettingsModel } from '../hooks/use-profile-settings';
import type { SettingsQueries } from '../hooks/use-settings-queries';
import type { SectionId } from '../constants';
import { PLUGINS } from '../constants';
import type { ApplyMode } from '../../../lib/types';
import { RulesPanel } from '../../applications/components/rules-panel';
import { QaMemoryPlaybookPanel } from './qa-memory-playbook-panel';

export type AutomationTabProps = ProfileSettingsModel & { queries: SettingsQueries; savedSection: SectionId | null };

export function AutomationTab(props: AutomationTabProps) {
  const { t } = useTranslation();
  const { mode, setMode, cap, setCap, automationDirty, markAutomationDirty, resetAutomation, saveAutomation, savedSection, stopPreparing, autoStopped, pluginState, togglePlugin } = props;
  const { q } = props.queries;
  return (
    <>
          <section className="card p-5" aria-labelledby="mode"><h2 id="mode" className="text-lg font-semibold text-ink">{t('settings.automation.heading')}</h2>
            <fieldset><legend className="sr-only">{t('settings.automation.modeLegend')}</legend>
              <div className="mt-2 flex flex-wrap gap-3">{(['review', 'hybrid', 'auto'] as ApplyMode[]).map((m) => (
                <label
                  key={m}
                  className={`flex min-h-touch cursor-pointer items-center gap-2 rounded-lg border px-4 text-sm font-semibold capitalize transition-colors ${
                    mode === m ? 'border-primary bg-primary-subtle text-ink' : 'border-border text-ink hover:bg-surface-muted'
                  }`}
                >
                  <input type="radio" name="mode" value={m} checked={mode === m} onChange={() => { setMode(m); markAutomationDirty(); }} className="h-4 w-4" />
                  <span>{m}{m === 'review' ? t('settings.automation.defaultTag') : ''}</span>
                </label>
              ))}
              </div></fieldset>
            <p className="mt-2 text-sm text-muted">{t('settings.automation.summaryLine')}</p>
            <ul className="mt-2 space-y-1 text-sm text-muted">
              <li><strong className="text-ink">{t('settings.automation.reviewLabel')}</strong> {t('settings.automation.reviewDesc')}</li>
              <li><strong className="text-ink">{t('settings.automation.hybridLabel')}</strong> {t('settings.automation.hybridDesc')}</li>
              <li><strong className="text-ink">{t('settings.automation.autoLabel')}</strong> {t('settings.automation.autoDesc', { cap })}</li>
            </ul>
            <p className="mt-2 text-sm text-muted">{t('settings.automation.approvalRuleNote')}</p>
            <div className="mt-3 flex flex-wrap items-end gap-3">
              <div><label htmlFor="cap" className="text-sm font-semibold text-ink">{t('settings.automation.capLabel')}</label><input id="cap" className="input mt-1 w-32" type="number" min={1} max={50} value={cap} onChange={(e) => { setCap(Math.min(50, Math.max(1, Number(e.target.value) || 10))); markAutomationDirty(); }} /></div>
              <span className="text-sm text-muted">{t('settings.automation.preparedToday', { count: q.data?.autoAppliedToday ?? 0, cap, tz: q.data?.timezone ?? 'UTC' })}</span>
            </div>
            <div className="mt-6 flex flex-wrap items-center gap-3">
              <button type="button" className="btn-primary" onClick={() => saveAutomation.mutate()} disabled={saveAutomation.isPending || !automationDirty}>{saveAutomation.isPending ? t('common.saving') : t('settings.automation.saveAutomation')}</button>
              <button type="button" className="btn-secondary" disabled={!automationDirty} onClick={resetAutomation}>{t('common.resetToSaved')}</button>
              {savedSection === 'automation' && <p role="status" className="text-sm font-semibold" style={{ color: 'var(--color-success)' }}>{t('common.saved')}</p>}
              {automationDirty && savedSection !== 'automation' && <p className="text-sm text-muted">{t('common.unsavedChanges')}</p>}
            </div>
            <div className="mt-6 border-t border-border pt-4">
              <button type="button" className={autoStopped ? 'btn-primary' : 'btn-danger'} aria-pressed={autoStopped} disabled={stopPreparing.isPending} onClick={() => stopPreparing.mutate(!autoStopped)}>
                {autoStopped ? t('settings.automation.resumePreparing') : t('settings.automation.stopPreparing')}
              </button>
              <p className="mt-2 text-sm text-muted">{t('settings.automation.stopPreparingNote')}</p>
            </div>
          </section>
          <section className="card mt-6 p-5" aria-labelledby="automation-features">
            <h3 id="automation-features" className="text-base font-semibold text-ink">{t('settings.automation.featuresHeading')}</h3>
            <ul className="mt-3 divide-y border-t border-border">{PLUGINS.map((p) => {
              const isOn = Boolean(pluginState[p.id]);
              return (
                <li key={p.id} className="flex items-center justify-between gap-4 py-3 first:pt-3 last:pb-0">
                  <span>
                    <strong className="text-sm text-ink">{t(`settings.automation.plugins.${p.id}.name`, { defaultValue: p.name })}</strong>
                    <span className="block text-sm text-muted">{t(`settings.automation.plugins.${p.id}.desc`, { defaultValue: p.desc })}</span>
                  </span>
                  <button
                    type="button"
                    className={`inline-flex min-h-[36px] shrink-0 items-center gap-2 rounded-full border px-3 py-1 text-xs font-semibold transition-colors ${
                      isOn ? 'border-primary-border bg-primary-subtle text-ink' : 'border-border bg-surface-muted text-muted'
                    }`}
                    aria-pressed={isOn}
                    onClick={() => togglePlugin.mutate({ id: p.id, enabled: !isOn })}
                  >
                    <span
                      aria-hidden="true"
                      className="inline-block h-2.5 w-2.5 rounded-full"
                      style={{ background: isOn ? 'var(--color-success)' : 'var(--color-muted)' }}
                    />
                    <span>{isOn ? t('common.on') : t('common.off')}</span>
                  </button>
                </li>
              );
            })}
            </ul>
          </section>
      <RulesPanel />
      <details className="card mt-6 p-5" data-testid="qa-memory-details">
        <summary className="cursor-pointer text-base font-semibold text-ink">
          {t('settings.automation.qaMemorySummary')}
        </summary>
        <p className="mt-1 text-sm text-muted">{t('settings.automation.qaMemoryDesc')}</p>
        <div className="mt-4">
          <QaMemoryPlaybookPanel />
        </div>
      </details>
    </>
  );
}
