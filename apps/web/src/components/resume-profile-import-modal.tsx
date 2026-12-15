import { useEffect, useId, useMemo, useRef, useState, type DragEvent } from 'react';
import { createPortal } from 'react-dom';
import { useQueryClient } from '@tanstack/react-query';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../lib/api';
import { useToastStore } from '../store/toast-store';
import type {
  ExtractedProfileFields,
  JobType,
  Profile,
  ProfileUpdateInput,
  RemotePreference,
  ResumeContent,
} from '../lib/types';

const ACCEPTED_EXTS = ['.pdf', '.docx', '.txt', '.md'];
const MAX_FILE_BYTES = 5 * 1024 * 1024;
const VALID_JOB_TYPES = new Set<JobType>(['full-time', 'part-time', 'contract', 'casual', 'internship']);
const VALID_REMOTE_PREFS = new Set<RemotePreference>(['remote', 'hybrid', 'onsite', 'any']);

export const COMPLETE_PROFILE_AGENT_PROMPT =
  'Check my profile for missing fields and ask me to complete the remaining ones.';

type ImportStage = 'idle' | 'uploading' | 'parsing' | 'extracting' | 'review';
type FieldKey =
  | 'fullName' | 'phone' | 'location' | 'linkedinUrl' | 'portfolioUrl' | 'roles' | 'experienceYears'
  | 'industries' | 'jobTypes' | 'remotePreference' | 'workAuthorization' | 'requiresSponsorship'
  | 'noticePeriod' | 'willingToRelocate';

/** The core profile fields the Assistant is asked to complete when empty. */
export interface CoreProfileSnapshot {
  fullName?: string | null;
  phone?: string | null;
  locations?: string[];
  linkedinUrl?: string | null;
  portfolioUrl?: string | null;
  roles?: string[];
  industries?: string[];
  jobTypes?: string[];
  remotePreference?: RemotePreference | string | null;
  experienceYears?: number | null;
  salaryMin?: number | null;
  workAuthorization?: string | null;
  requiresSponsorship?: boolean | null;
  noticePeriod?: string | null;
  willingToRelocate?: boolean | null;
}

/** Declaration order is the order gaps are listed and counted in. */
export const CORE_PROFILE_FIELDS: ReadonlyArray<keyof CoreProfileSnapshot> = [
  'fullName', 'phone', 'locations', 'roles', 'industries', 'jobTypes', 'remotePreference',
  'experienceYears', 'salaryMin', 'workAuthorization', 'requiresSponsorship', 'noticePeriod',
  'willingToRelocate', 'linkedinUrl', 'portfolioUrl',
];

function isBlankCoreValue(value: unknown): boolean {
  if (value === null || value === undefined) return true;
  if (typeof value === 'string') return !value.trim();
  if (Array.isArray(value)) return value.filter((v) => String(v ?? '').trim()).length === 0;
  if (typeof value === 'number') return !Number.isFinite(value);
  return false; // false / 0 are real answers, not blanks
}

/** Core profile fields still empty in the snapshot (single source of truth
 * for both the import modal's hand-off and the Settings completeness bar). */
export function missingProfileCoreFields(snapshot: CoreProfileSnapshot | null | undefined): Array<keyof CoreProfileSnapshot> {
  if (!snapshot) return [...CORE_PROFILE_FIELDS];
  return CORE_PROFILE_FIELDS.filter((key) => isBlankCoreValue(snapshot[key]));
}

export function coreFieldLabelKey(key: keyof CoreProfileSnapshot | string): string {
  if (key === 'locations' || key === 'location') return 'profileImport.fields.location';
  if (key === 'salaryMin') return 'profileImport.fields.salaryMin';
  return `profileImport.fields.${key}`;
}

export type CurrentProfileSnapshot = CoreProfileSnapshot;

export interface AppliedProfileImport extends CoreProfileSnapshot {
  industries?: string[];
  jobTypes?: JobType[];
  remotePreference?: RemotePreference;
  resumeContent?: ResumeContent | Record<string, unknown> | null;
}

export interface ResumeProfileImportModalProps {
  open: boolean;
  onClose: () => void;
  profileId?: string | null;
  currentProfile?: CurrentProfileSnapshot | Profile | null;
  /** Optional pre-extracted fields (e.g. from just-uploaded Master Resume on /resume). */
  initialExtracted?: ExtractedProfileFields | null;
  initialResumeContent?: ResumeContent | Record<string, unknown> | null;
  /** Show checkbox to also save extracted resumeContent as Master Resume. */
  showSaveMasterOption?: boolean;
  /** Optional local callback (e.g. OnboardingModal fills form fields instead of calling PATCH directly).
   * In local mode resumeContent is included in the payload so the caller can persist it. */
  onApplyLocal?: (selected: AppliedProfileImport) => void;
  /** Called after server persistence succeeds. */
  onApplied?: (selected: AppliedProfileImport) => void;
}

interface DiffRow {
  key: FieldKey;
  labelKey: string;
  currentDisplay: string;
  extractedDisplay: string;
}

function isAllowedResumeFile(filename: string): boolean {
  const lower = filename.toLowerCase();
  return ACCEPTED_EXTS.some((ext) => lower.endsWith(ext));
}

export function extractedFieldsFromResumeContent(content: ResumeContent): ExtractedProfileFields {
  const roles = Array.from(
    new Set(
      [
        ...(content.headline ? [String(content.headline).trim()] : []),
        ...((content.experience ?? []).map((e) => e.role?.trim()).filter((r): r is string => Boolean(r))),
      ].filter(Boolean),
    ),
  ).slice(0, 5);
  return {
    fullName: content.fullName ?? (content as { name?: string }).name ?? null,
    email: content.email ?? null,
    phone: content.phone ?? null,
    location: content.location ?? null,
    linkedinUrl: content.linkedin ?? null,
    portfolioUrl: content.portfolio ?? content.github ?? null,
    roles,
    skills: Array.isArray(content.skills) ? content.skills : [],
    summary: content.summary ?? null,
  };
}

function normalizeExtractedLocations(loc: string | string[] | null | undefined): string[] {
  if (Array.isArray(loc)) {
    return loc.map((s) => String(s).trim()).filter(Boolean);
  }
  if (typeof loc === 'string' && loc.trim()) {
    return loc.split(',').map((s) => s.trim()).filter(Boolean);
  }
  return [];
}

function normalizeJobTypes(raw: string[] | undefined): JobType[] {
  if (!Array.isArray(raw)) return [];
  return raw
    .map((v) => String(v).trim().toLowerCase() as JobType)
    .filter((v): v is JobType => VALID_JOB_TYPES.has(v));
}

function normalizeRemotePref(raw: RemotePreference | string | null | undefined): RemotePreference | null {
  if (!raw) return null;
  const cleaned = String(raw).trim().toLowerCase() as RemotePreference;
  return VALID_REMOTE_PREFS.has(cleaned) ? cleaned : null;
}

function formatBoolDisplay(val: boolean | null | undefined, t: TFunction): string {
  if (val === true) return t('common.yes');
  if (val === false) return t('common.no');
  return '—';
}

function buildDiffRows(
  extracted: ExtractedProfileFields | null,
  current: CurrentProfileSnapshot | Profile | null | undefined,
  t: TFunction,
): DiffRow[] {
  if (!extracted) return [];
  const curName = current && 'fullName' in current ? (current.fullName ?? '') : '';
  const curLocs = (current?.locations ?? []).join(', ');
  const curRoles = (current?.roles ?? []).join(', ');
  const curIndustries = (current?.industries ?? []).join(', ');
  const curJobTypes = (current?.jobTypes ?? []).join(', ');
  const curRemote = current?.remotePreference ? String(current.remotePreference) : '';
  const rows: DiffRow[] = [];

  if (extracted.fullName?.trim()) {
    rows.push({
      key: 'fullName',
      labelKey: 'profileImport.fields.fullName',
      currentDisplay: curName || '—',
      extractedDisplay: extracted.fullName.trim(),
    });
  }
  if (extracted.phone?.trim()) {
    rows.push({
      key: 'phone',
      labelKey: 'profileImport.fields.phone',
      currentDisplay: current?.phone || '—',
      extractedDisplay: extracted.phone.trim(),
    });
  }
  const extractedLocs = normalizeExtractedLocations(extracted.location);
  if (extractedLocs.length > 0) {
    rows.push({
      key: 'location',
      labelKey: 'profileImport.fields.location',
      currentDisplay: curLocs || '—',
      extractedDisplay: extractedLocs.join(', '),
    });
  }
  if (extracted.linkedinUrl?.trim()) {
    rows.push({
      key: 'linkedinUrl',
      labelKey: 'profileImport.fields.linkedinUrl',
      currentDisplay: current?.linkedinUrl || '—',
      extractedDisplay: extracted.linkedinUrl.trim(),
    });
  }
  if (extracted.portfolioUrl?.trim()) {
    rows.push({
      key: 'portfolioUrl',
      labelKey: 'profileImport.fields.portfolioUrl',
      currentDisplay: current?.portfolioUrl || '—',
      extractedDisplay: extracted.portfolioUrl.trim(),
    });
  }
  if (Array.isArray(extracted.roles) && extracted.roles.filter(Boolean).length > 0) {
    rows.push({
      key: 'roles',
      labelKey: 'profileImport.fields.roles',
      currentDisplay: curRoles || '—',
      extractedDisplay: extracted.roles.filter(Boolean).join(', '),
    });
  }
  if (Array.isArray(extracted.industries) && extracted.industries.filter(Boolean).length > 0) {
    rows.push({
      key: 'industries',
      labelKey: 'profileImport.fields.industries',
      currentDisplay: curIndustries || '—',
      extractedDisplay: extracted.industries.filter(Boolean).join(', '),
    });
  }
  const extractedJobTypes = normalizeJobTypes(extracted.jobTypes);
  if (extractedJobTypes.length > 0) {
    rows.push({
      key: 'jobTypes',
      labelKey: 'profileImport.fields.jobTypes',
      currentDisplay: curJobTypes || '—',
      extractedDisplay: extractedJobTypes.join(', '),
    });
  }
  const extractedRemote = normalizeRemotePref(extracted.remotePreference);
  if (extractedRemote) {
    rows.push({
      key: 'remotePreference',
      labelKey: 'profileImport.fields.remotePreference',
      currentDisplay: curRemote || '—',
      extractedDisplay: extractedRemote,
    });
  }
  if (typeof extracted.experienceYears === 'number' && Number.isFinite(extracted.experienceYears)) {
    rows.push({
      key: 'experienceYears',
      labelKey: 'profileImport.fields.experienceYears',
      currentDisplay: current?.experienceYears != null ? String(current.experienceYears) : '—',
      extractedDisplay: String(extracted.experienceYears),
    });
  }
  if (extracted.workAuthorization?.trim()) {
    rows.push({
      key: 'workAuthorization',
      labelKey: 'profileImport.fields.workAuthorization',
      currentDisplay: current?.workAuthorization || '—',
      extractedDisplay: extracted.workAuthorization.trim(),
    });
  }
  if (typeof extracted.requiresSponsorship === 'boolean') {
    rows.push({
      key: 'requiresSponsorship',
      labelKey: 'profileImport.fields.requiresSponsorship',
      currentDisplay: formatBoolDisplay(current?.requiresSponsorship, t),
      extractedDisplay: formatBoolDisplay(extracted.requiresSponsorship, t),
    });
  }
  if (extracted.noticePeriod?.trim()) {
    rows.push({
      key: 'noticePeriod',
      labelKey: 'profileImport.fields.noticePeriod',
      currentDisplay: current?.noticePeriod || '—',
      extractedDisplay: extracted.noticePeriod.trim(),
    });
  }
  if (typeof extracted.willingToRelocate === 'boolean') {
    rows.push({
      key: 'willingToRelocate',
      labelKey: 'profileImport.fields.willingToRelocate',
      currentDisplay: formatBoolDisplay(current?.willingToRelocate, t),
      extractedDisplay: formatBoolDisplay(extracted.willingToRelocate, t),
    });
  }
  return rows;
}

export function ResumeProfileImportModal(props: ResumeProfileImportModalProps) {
  if (!props.open) return null;
  return <ResumeProfileImportDialog {...props} />;
}

function ResumeProfileImportDialog({
  onClose,
  profileId,
  currentProfile,
  initialExtracted = null,
  initialResumeContent = null,
  showSaveMasterOption = true,
  onApplyLocal,
  onApplied,
}: ResumeProfileImportModalProps) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const addToast = useToastStore((s) => s.addToast);
  const titleId = useId();
  const fileInputId = useId();
  const closeBtnRef = useRef<HTMLButtonElement | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [stage, setStage] = useState<ImportStage>(() => (initialExtracted ? 'review' : 'idle'));
  const [dragging, setDragging] = useState(false);
  const [extracted, setExtracted] = useState<ExtractedProfileFields | null>(() => initialExtracted);
  const [resumeContent, setResumeContent] = useState<ResumeContent | Record<string, unknown> | null>(() => initialResumeContent);
  const [selectedKeys, setSelectedKeys] = useState<Set<FieldKey>>(
    () => new Set(buildDiffRows(initialExtracted, currentProfile, t).map((r) => r.key)),
  );
  const [saveMaster, setSaveMaster] = useState(() => Boolean(!initialExtracted && showSaveMasterOption));
  const [applying, setApplying] = useState(false);
  const [error, setError] = useState('');

  const rows = useMemo(() => buildDiffRows(extracted, currentProfile, t), [extracted, currentProfile, t]);

  useEffect(() => {
    closeBtnRef.current?.focus();
  }, []);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !applying && stage !== 'uploading' && stage !== 'parsing' && stage !== 'extracting') {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [applying, stage, onClose]);

  const isExtracting = stage === 'uploading' || stage === 'parsing' || stage === 'extracting';

  async function processFile(file: File) {
    setError('');
    if (!isAllowedResumeFile(file.name)) {
      setError(t('profileImport.invalidFileType'));
      return;
    }
    if (file.size > MAX_FILE_BYTES) {
      setError(t('profileImport.fileTooLarge'));
      return;
    }

    setStage('uploading');
    const parseTimer = window.setTimeout(() => setStage((s) => (s === 'uploading' ? 'parsing' : s)), 250);
    const extractTimer = window.setTimeout(() => setStage((s) => (s === 'parsing' ? 'extracting' : s)), 600);
    try {
      const result = await api.extractProfileFromResume(file, profileId ?? undefined);
      window.clearTimeout(parseTimer);
      window.clearTimeout(extractTimer);
      const nextExtracted = result.extracted ?? {};
      setExtracted(nextExtracted);
      setResumeContent(result.resumeContent ?? null);
      const nextRows = buildDiffRows(nextExtracted, currentProfile, t);
      setSelectedKeys(new Set(nextRows.map((r) => r.key)));
      setSaveMaster(Boolean(showSaveMasterOption && result.resumeContent && Object.keys(result.resumeContent).length > 0));
      setStage('review');
    } catch (err) {
      window.clearTimeout(parseTimer);
      window.clearTimeout(extractTimer);
      setStage('idle');
      setError(err instanceof ApiError ? err.message : t('profileImport.extractFailed'));
    }
  }

  function handleDrop(e: DragEvent<HTMLDivElement>) {
    e.preventDefault();
    setDragging(false);
    if (isExtracting) return;
    const file = e.dataTransfer.files?.[0];
    if (file) void processFile(file);
  }

  function toggleKey(key: FieldKey) {
    setSelectedKeys((prev) => {
      const next = new Set(prev);
      if (next.has(key)) next.delete(key);
      else next.add(key);
      return next;
    });
  }

  async function handleApply() {
    if (!extracted || applying) return;
    const payload: AppliedProfileImport = {};
    if (selectedKeys.has('fullName') && extracted.fullName?.trim()) payload.fullName = extracted.fullName.trim();
    if (selectedKeys.has('phone') && extracted.phone?.trim()) payload.phone = extracted.phone.trim();
    const extractedLocs = normalizeExtractedLocations(extracted.location);
    if (selectedKeys.has('location') && extractedLocs.length > 0) {
      payload.locations = extractedLocs;
    }
    if (selectedKeys.has('linkedinUrl') && extracted.linkedinUrl?.trim()) payload.linkedinUrl = extracted.linkedinUrl.trim();
    if (selectedKeys.has('portfolioUrl') && extracted.portfolioUrl?.trim()) payload.portfolioUrl = extracted.portfolioUrl.trim();
    if (selectedKeys.has('roles') && extracted.roles?.length) payload.roles = extracted.roles.filter(Boolean);
    if (selectedKeys.has('industries') && extracted.industries?.length) payload.industries = extracted.industries.filter(Boolean);
    const extractedJobTypes = normalizeJobTypes(extracted.jobTypes);
    if (selectedKeys.has('jobTypes') && extractedJobTypes.length > 0) payload.jobTypes = extractedJobTypes;
    const extractedRemote = normalizeRemotePref(extracted.remotePreference);
    if (selectedKeys.has('remotePreference') && extractedRemote) payload.remotePreference = extractedRemote;
    if (selectedKeys.has('experienceYears') && typeof extracted.experienceYears === 'number') {
      payload.experienceYears = extracted.experienceYears;
    }
    if (selectedKeys.has('workAuthorization') && extracted.workAuthorization?.trim()) {
      payload.workAuthorization = extracted.workAuthorization.trim();
    }
    if (selectedKeys.has('requiresSponsorship') && typeof extracted.requiresSponsorship === 'boolean') {
      payload.requiresSponsorship = extracted.requiresSponsorship;
    }
    if (selectedKeys.has('noticePeriod') && extracted.noticePeriod?.trim()) {
      payload.noticePeriod = extracted.noticePeriod.trim();
    }
    if (selectedKeys.has('willingToRelocate') && typeof extracted.willingToRelocate === 'boolean') {
      payload.willingToRelocate = extracted.willingToRelocate;
    }
    if (resumeContent && (saveMaster || onApplyLocal)) {
      payload.resumeContent = resumeContent;
    }

    if (onApplyLocal) {
      onApplyLocal(payload);
      addToast('success', t('profileImport.appliedLocalToast'));
      onClose();
      return;
    }

    setApplying(true);
    setError('');
    try {
      if (payload.fullName && typeof api.updateMe === 'function') {
        await api.updateMe(payload.fullName);
      }
      const profilePatch: ProfileUpdateInput = {};
      if (payload.phone !== undefined) profilePatch.phone = payload.phone;
      if (payload.locations !== undefined) profilePatch.locations = payload.locations;
      if (payload.linkedinUrl !== undefined) profilePatch.linkedinUrl = payload.linkedinUrl;
      if (payload.portfolioUrl !== undefined) profilePatch.portfolioUrl = payload.portfolioUrl;
      if (payload.roles !== undefined) profilePatch.roles = payload.roles;
      if (payload.industries !== undefined) profilePatch.industries = payload.industries;
      if (payload.jobTypes !== undefined) profilePatch.jobTypes = payload.jobTypes;
      if (payload.remotePreference !== undefined) profilePatch.remotePreference = payload.remotePreference;
      if (payload.experienceYears !== undefined) profilePatch.experienceYears = payload.experienceYears;
      if (payload.workAuthorization !== undefined) profilePatch.workAuthorization = payload.workAuthorization;
      if (payload.requiresSponsorship !== undefined) profilePatch.requiresSponsorship = payload.requiresSponsorship;
      if (payload.noticePeriod !== undefined) profilePatch.noticePeriod = payload.noticePeriod;
      if (payload.willingToRelocate !== undefined) profilePatch.willingToRelocate = payload.willingToRelocate;

      if (profileId && Object.keys(profilePatch).length > 0 && typeof api.updateProfile === 'function') {
        await api.updateProfile(profileId, profilePatch);
      }
      if (saveMaster && resumeContent && typeof api.updateMasterResume === 'function') {
        await api.updateMasterResume(
          resumeContent as Record<string, unknown>,
          profileId ? { profileId } : undefined,
        );
      }
      void qc.invalidateQueries({ queryKey: ['profiles'] });
      void qc.invalidateQueries({ queryKey: ['settings'] });
      void qc.invalidateQueries({ queryKey: ['me'] });
      void qc.invalidateQueries({ queryKey: ['master-resume'] });
      addToast('success', t('profileImport.appliedToast'));
      onApplied?.(payload);
      onClose();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t('profileImport.applyFailed'));
    } finally {
      setApplying(false);
    }
  }

  const STAGES: Array<{ id: ImportStage; label: string }> = [
    { id: 'uploading', label: t('profileImport.stages.uploading') },
    { id: 'parsing', label: t('profileImport.stages.parsing') },
    { id: 'extracting', label: t('profileImport.stages.extracting') },
  ];
  const stageIdx = STAGES.findIndex((s) => s.id === stage);

  const modal = (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4"
      style={{ background: 'var(--color-overlay)' }}
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget && !applying && !isExtracting) onClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="resume-profile-import-modal"
        className="card flex max-h-[90vh] w-full max-w-2xl flex-col overflow-hidden"
        style={{ background: 'var(--color-surface)' }}
      >
        <header className="flex items-start justify-between gap-3 border-b border-border px-5 py-4">
          <div>
            <h2 id={titleId} className="text-lg font-bold text-ink">{t('profileImport.title')}</h2>
            <p className="mt-0.5 text-sm text-muted">{t('profileImport.subtitle')}</p>
          </div>
          <button
            ref={closeBtnRef}
            type="button"
            className="btn-secondary min-h-touch text-xs"
            disabled={applying || isExtracting}
            onClick={onClose}
          >
            {t('common.close')}
          </button>
        </header>

        <div className="flex-1 space-y-4 overflow-y-auto px-5 py-4">
          {error && (
            <p
              role="alert"
              className="rounded border px-3 py-2 text-sm font-semibold"
              style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)', borderColor: 'var(--color-border)' }}
            >
              {error}
            </p>
          )}

          {stage !== 'review' && (
            <div
              onDragOver={(e) => { e.preventDefault(); setDragging(true); }}
              onDragLeave={() => setDragging(false)}
              onDrop={handleDrop}
              className="rounded-lg border-2 border-dashed p-6 text-center transition-colors"
              style={{
                borderColor: dragging ? 'var(--color-primary)' : 'var(--color-border)',
                background: dragging ? 'var(--color-primary-subtle)' : 'var(--color-surface-muted)',
              }}
            >
              <p className="text-sm font-semibold text-ink">{t('profileImport.dropzoneHeading')}</p>
              <p className="mt-1 text-xs text-muted">{t('profileImport.dropzoneHint')}</p>
              <input
                ref={fileInputRef}
                id={fileInputId}
                type="file"
                accept=".pdf,.docx,.txt,.md"
                disabled={isExtracting}
                aria-label={t('profileImport.fileInputAria')}
                className="sr-only"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) void processFile(file);
                  e.target.value = '';
                }}
              />
              <button
                type="button"
                className="btn-primary mt-3"
                disabled={isExtracting}
                onClick={() => fileInputRef.current?.click()}
              >
                {t('profileImport.chooseFile')}
              </button>

              {isExtracting && (
                <div role="status" className="mt-4 space-y-2">
                  <ol className="flex flex-wrap justify-center gap-2 text-xs font-semibold">
                    {STAGES.map((st, idx) => (
                      <li
                        key={st.id}
                        className="rounded-full border px-2.5 py-1"
                        style={
                          idx <= stageIdx
                            ? { background: 'var(--color-primary-subtle)', color: 'var(--color-primary)', borderColor: 'var(--color-primary-border)' }
                            : { background: 'var(--color-surface)', color: 'var(--color-muted)', borderColor: 'var(--color-border)' }
                        }
                      >
                        {idx < stageIdx ? '✓ ' : ''}{st.label}
                      </li>
                    ))}
                  </ol>
                </div>
              )}
            </div>
          )}

          {stage === 'review' && (
            <div className="space-y-3">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-base font-semibold text-ink">{t('profileImport.reviewHeading')}</h3>
                {!initialExtracted && (
                  <button
                    type="button"
                    className="btn-ghost text-xs"
                    disabled={applying}
                    onClick={() => {
                      setStage('idle');
                      setExtracted(null);
                      setResumeContent(null);
                    }}
                  >
                    {t('profileImport.uploadDifferent')}
                  </button>
                )}
              </div>
              <p className="text-xs text-muted">{t('profileImport.reviewHint')}</p>

              {rows.length === 0 ? (
                <p className="rounded border border-border p-4 text-sm text-muted">
                  {t('profileImport.noFieldsFound')}
                </p>
              ) : (
                <ul className="divide-y rounded-lg border border-border" aria-label={t('profileImport.diffListAria')}>
                  {rows.map((row) => (
                    <li key={row.key} className="flex items-start gap-3 p-3 text-sm">
                      <input
                        type="checkbox"
                        className="mt-1 h-4 w-4 shrink-0"
                        checked={selectedKeys.has(row.key)}
                        disabled={applying}
                        aria-label={t(row.labelKey)}
                        onChange={() => toggleKey(row.key)}
                      />
                      <div className="min-w-0 flex-1">
                        <p className="font-semibold text-ink">{t(row.labelKey)}</p>
                        <p className="mt-0.5 break-words text-xs text-muted">
                          <span className="line-through">{row.currentDisplay}</span>
                          {' → '}
                          <strong className="text-ink">{row.extractedDisplay}</strong>
                        </p>
                      </div>
                    </li>
                  ))}
                </ul>
              )}

              {showSaveMasterOption && !onApplyLocal && resumeContent && Object.keys(resumeContent).length > 0 && (
                <label className="flex items-center gap-2 rounded-lg border border-border p-3 text-sm font-medium text-ink">
                  <input
                    type="checkbox"
                    className="h-4 w-4"
                    checked={saveMaster}
                    disabled={applying}
                    onChange={(e) => setSaveMaster(e.target.checked)}
                  />
                  <span>{t('profileImport.saveAsMasterOption')}</span>
                </label>
              )}
            </div>
          )}

        </div>

        <footer className="flex flex-wrap items-center justify-end gap-2 border-t border-border px-5 py-3">
          <button
            type="button"
            className="btn-secondary min-h-touch text-xs"
            disabled={applying || isExtracting}
            onClick={onClose}
          >
            {t('common.cancel')}
          </button>
          {stage === 'review' && (
            <button
              type="button"
              className="btn-primary min-h-touch text-xs"
              disabled={applying || (selectedKeys.size === 0 && !saveMaster)}
              onClick={() => void handleApply()}
            >
              {applying ? t('common.saving') : t('profileImport.applySelected')}
            </button>
          )}
        </footer>
      </div>
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(modal, document.body) : modal;
}
