import { useTranslation } from 'react-i18next';
import type { WorkspaceContext } from '../../../lib/types';

interface ActionChipDef {
  key: string;
  message: string;
}

const DEFAULT_CHIPS: readonly ActionChipDef[] = [
  { key: 'findJobs', message: 'Find jobs' },
  { key: 'tailorResume', message: 'Tailor my resume' },
  { key: 'showApplications', message: 'Show my applications' },
];

const JOB_DETAIL_CHIPS: readonly ActionChipDef[] = [
  { key: 'tailorForJob', message: 'Tailor my resume for this job' },
  { key: 'checkSkillsGap', message: 'Check my skills gap for this job' },
  { key: 'prepareApplication', message: 'Prepare application for this job' },
];

const APPLICATION_DETAIL_CHIPS: readonly ActionChipDef[] = [
  { key: 'draftFollowUp', message: 'Draft a follow-up for this application' },
  { key: 'prepInterview', message: 'Prepare me for the interview for this application' },
];

const RESUME_CHIPS: readonly ActionChipDef[] = [
  { key: 'reviewLikeRecruiter', message: 'Review my resume like a recruiter' },
  { key: 'checkSkillsGap', message: 'Check my skills gap' },
  { key: 'completeProfile', message: 'Check my profile for missing fields and ask me to complete the remaining ones.' },
];

const SETTINGS_CHIPS: readonly ActionChipDef[] = [
  { key: 'completeProfile', message: 'Check my profile for missing fields and ask me to complete the remaining ones.' },
  { key: 'findJobs', message: 'Find jobs' },
];

const INTERVIEW_CHIPS: readonly ActionChipDef[] = [
  { key: 'mockInterviewPrep', message: 'Run mock interview prep' },
  { key: 'showApplications', message: 'Show my applications' },
];

function chipsForContext(ctx: WorkspaceContext | null): readonly ActionChipDef[] {
  if (!ctx) return DEFAULT_CHIPS;
  if (ctx.section === 'jobs' && ctx.jobId) return JOB_DETAIL_CHIPS;
  if (ctx.section === 'applications' && ctx.applicationId) return APPLICATION_DETAIL_CHIPS;
  if (ctx.section === 'resume') return RESUME_CHIPS;
  if (ctx.section === 'settings') return SETTINGS_CHIPS;
  if (ctx.section === 'interview') return INTERVIEW_CHIPS;
  return DEFAULT_CHIPS;
}

export interface ActionChipsProps {
  workspaceContext: WorkspaceContext | null;
  disabled?: boolean;
  onSelect: (message: string) => void;
}

export function ActionChips({ workspaceContext, disabled = false, onSelect }: ActionChipsProps) {
  const { t } = useTranslation();
  const chips = chipsForContext(workspaceContext);
  const entityLabel = workspaceContext?.jobTitle || workspaceContext?.applicationId || null;
  const company = workspaceContext?.jobTitle && workspaceContext?.company ? workspaceContext.company : null;

  return (
    <div className="border-b border-border px-4 py-2">
      {entityLabel && (
        <div className="mb-1.5 flex items-center">
          <span
            data-testid="workspace-context-pill"
            className="inline-flex max-w-full items-center gap-1.5 rounded-full border border-border px-2.5 py-0.5 text-[11px] font-medium text-ink"
            style={{ background: 'var(--color-surface-muted)' }}
            title={company ? `${entityLabel} · ${company}` : entityLabel}
          >
            <span
              aria-hidden="true"
              className="h-1.5 w-1.5 shrink-0 rounded-full"
              style={{ background: 'var(--color-accent)' }}
            />
            <span className="truncate">{t('agent.context.viewing', { label: entityLabel })}</span>
            {company && <span className="shrink-0 text-muted">· {company}</span>}
          </span>
        </div>
      )}
      <div
        className="flex flex-wrap gap-1.5"
        role="group"
        aria-label={t('agent.quickActionsLabel')}
      >
        {chips.map((chip) => (
          <button
            key={chip.key}
            type="button"
            className="btn-pill shrink-0 whitespace-nowrap py-1.5 text-xs"
            disabled={disabled}
            onClick={() => onSelect(chip.message)}
          >
            {t(`agent.quickActions.${chip.key}`)}
          </button>
        ))}
      </div>
    </div>
  );
}
