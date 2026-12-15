import { useEffect, useRef, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { api, ApiError } from '../../lib/api';
import type { CoverLetter, CoverLetterContent, ExtractedProfileFields, Profile, ResumeCertification, ResumeContent, ResumeProject, TailoredResume, TailorLanguageMode, TailorProgressEvent } from '../../lib/types';
import { BackendOffline, EmptyState } from '@cios/design-system';
import { ResumePreview } from './components/resume-preview';
import { TailoringProgressView } from './components/tailoring-progress-view';
import { DocumentReviewModal } from './components/document-review-modal';
import { MasterBuilderModal } from './components/master-builder-modal';
import { runTailorSession } from './utils/tailor-session';
import { normalizeCertifications } from './utils/certifications';
import { useAppStore } from '../../store/app-store';
import { ResumeProfileImportModal, extractedFieldsFromResumeContent } from '../../components/resume-profile-import-modal';

// Human labels for tailored-resume diff fields (the API returns raw
// field names such as "highlighted_skills").
const KNOWN_DIFF_FIELDS = new Set([
  'highlighted_skills',
  'gaps',
  'summary',
  'skills',
  'experience',
  'education',
  'headline',
]);
function diffLabel(field: string, t: TFunction): string {
  if (KNOWN_DIFF_FIELDS.has(field)) return t(`resume.diffFields.${field}`);
  return field.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
}

type ExperienceEntry = NonNullable<ResumeContent['experience']>[number];
type EducationEntry = NonNullable<ResumeContent['education']>[number];

const EMPTY_EXPERIENCE: ExperienceEntry = { role: '', company: '', start: '', end: '', bullets: [] };
const EMPTY_EDUCATION: EducationEntry = { qualification: '', institution: '', year: '' };
const EMPTY_PROJECT: ResumeProject = { name: '', description: '', url: '', technologies: [] };
const EMPTY_CERTIFICATION: ResumeCertification = { name: '', issuer: '', year: '' };

function coverLetterToPlainText(content: CoverLetterContent | Record<string, unknown> | undefined): string {
  if (!content) return '';
  const rec = content as Record<string, unknown>;
  if (typeof rec.body === 'string' && rec.body.trim()) return rec.body;
  if (typeof rec.text === 'string' && rec.text.trim()) return rec.text;
  const parts: string[] = [];
  if (typeof rec.greeting === 'string' && rec.greeting.trim()) parts.push(rec.greeting.trim());
  if (typeof rec.opening === 'string' && rec.opening.trim()) parts.push(rec.opening.trim());
  if (Array.isArray(rec.bodyParagraphs)) parts.push(...rec.bodyParagraphs.map((p) => String(p).trim()).filter(Boolean));
  else if (Array.isArray(rec.paragraphs)) parts.push(...rec.paragraphs.map((p) => String(p).trim()).filter(Boolean));
  if (typeof rec.closing === 'string' && rec.closing.trim()) parts.push(rec.closing.trim());
  if (typeof rec.signature === 'string' && rec.signature.trim()) parts.push(rec.signature.trim());
  return parts.join('\n\n');
}

export function ResumePage() {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [searchParams] = useSearchParams();
  const storeActiveProfile = useAppStore((s) => s.activeProfile);
  const setStoreActiveProfile = useAppStore((s) => s.setActiveProfile);
  const [msg, setMsg] = useState('');
  // Editor state — prefilled with the stored master resume values once
  // they load (never placeholders: what you see is what is stored).
  const [fullName, setFullName] = useState('');
  const [email, setEmail] = useState('');
  const [phone, setPhone] = useState('');
  const [location, setLocation] = useState('');
  const [linkedin, setLinkedin] = useState('');
  const [github, setGithub] = useState('');
  const [portfolio, setPortfolio] = useState('');
  const [headline, setHeadline] = useState('');
  const [summary, setSummary] = useState('');
  const [skillsText, setSkillsText] = useState('');
  const [experience, setExperience] = useState<ExperienceEntry[]>([]);
  const [education, setEducation] = useState<EducationEntry[]>([]);
  const [projects, setProjects] = useState<ResumeProject[]>([]);
  const [certifications, setCertifications] = useState<ResumeCertification[]>([]);
  const [languagesText, setLanguagesText] = useState('');
  const [hydratedKey, setHydratedKey] = useState('');
  // Sync-to-profile review modal state after upload or on demand.
  const [syncModalOpen, setSyncModalOpen] = useState(false);
  const [syncExtracted, setSyncExtracted] = useState<ExtractedProfileFields | null>(null);
  const [recentUploadReadyToSync, setRecentUploadReadyToSync] = useState(false);
  // Master cover letter editor state.
  const [masterCoverText, setMasterCoverText] = useState('');
  const [masterCoverHydratedKey, setMasterCoverHydratedKey] = useState('');
  const [masterCoverMsg, setMasterCoverMsg] = useState('');
  const [masterCoverCopied, setMasterCoverCopied] = useState(false);
  // Tailor target — deep-linkable from a job card (?jobId=…).
  const [jobId, setJobId] = useState(() => searchParams.get('jobId') ?? '');
  const [languageMode, setLanguageMode] = useState<TailorLanguageMode>('auto');
  const [tailored, setTailored] = useState<TailoredResume | null>(null);
  const [tailoredCover, setTailoredCover] = useState<CoverLetter | null>(null);
  const [progressEvent, setProgressEvent] = useState<TailorProgressEvent | null>(null);
  const [tailorStreamError, setTailorStreamError] = useState('');
  const [reviewOpen, setReviewOpen] = useState(false);
  const [builderOpen, setBuilderOpen] = useState(false);
  const [uploadError, setUploadError] = useState('');
  const [downloadingKey, setDownloadingKey] = useState<string | null>(null);
  const [downloadError, setDownloadError] = useState('');
  const [confirmDeleteDocId, setConfirmDeleteDocId] = useState<string | null>(null);
  const tailorAbortRef = useRef<AbortController | null>(null);
  const tailorBtnRef = useRef<HTMLButtonElement | null>(null);
  const reviewBtnRef = useRef<HTMLButtonElement | null>(null);
  const builderBtnRef = useRef<HTMLButtonElement | null>(null);
  const modalReturnFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => () => {
    tailorAbortRef.current?.abort();
  }, []);

  const profilesQ = useQuery({
    queryKey: ['profiles'],
    queryFn: () => api.listProfiles?.() ?? Promise.resolve([] as Profile[]),
    retry: false,
    enabled: typeof api.listProfiles === 'function',
  });
  const activeProfile = storeActiveProfile ?? profilesQ.data?.find((p) => p.isActive) ?? profilesQ.data?.[0] ?? null;
  const activeProfileId = activeProfile?.id;

  const master = useQuery({
    queryKey: ['master-resume', activeProfileId ?? 'active'],
    queryFn: () => api.getMasterResume(activeProfileId),
    retry: false,
  });

  const masterCoverQ = useQuery({
    queryKey: ['master-cover-letter', activeProfileId ?? 'active'],
    queryFn: () => api.getMasterCoverLetter(activeProfileId),
    retry: false,
    enabled: typeof api.getMasterCoverLetter === 'function',
  });
  const savedResumesQ = useQuery({
    queryKey: ['resumes', activeProfileId ?? 'active'],
    queryFn: () => api.listResumes(activeProfileId ? { profileId: activeProfileId } : undefined),
    retry: false,
    enabled: typeof api.listResumes === 'function',
  });

  useEffect(() => {
    if (!masterCoverQ.data) return;
    const key = `${activeProfileId ?? 'active'}-${masterCoverQ.data.id}-v${masterCoverQ.data.version}`;
    if (masterCoverHydratedKey === key) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- hydrates editable cover letter once per fetched version
    setMasterCoverText(coverLetterToPlainText(masterCoverQ.data.content));
    setMasterCoverHydratedKey(key);
  }, [masterCoverQ.data, activeProfileId, masterCoverHydratedKey]);

  useEffect(() => {
    if (master.isError && !(master.error instanceof ApiError && master.error.code === 'BACKEND_UNAVAILABLE')) {
      // eslint-disable-next-line react-hooks/set-state-in-effect -- resets the editable form when the master-resume query fails
      setFullName('');
      setEmail('');
      setPhone('');
      setLocation('');
      setLinkedin('');
      setGithub('');
      setPortfolio('');
      setHeadline('');
      setSummary('');
      setSkillsText('');
      setExperience([]);
      setEducation([]);
      setProjects([]);
      setCertifications([]);
      setLanguagesText('');
      setHydratedKey(`empty-${activeProfileId ?? 'active'}`);
      return;
    }
    if (!master.data) return;
    const key = `${activeProfileId ?? 'active'}-${master.data.id}-v${master.data.version}`;
    if (hydratedKey === key) return;
    const c = master.data.content;
    setFullName(String(c.fullName ?? (c as { name?: string }).name ?? ''));
    setEmail(String(c.email ?? ''));
    setPhone(String(c.phone ?? ''));
    setLocation(String(c.location ?? ''));
    setLinkedin(String(c.linkedin ?? ''));
    setGithub(String(c.github ?? ''));
    setPortfolio(String(c.portfolio ?? ''));
    setHeadline(String(c.headline ?? ''));
    setSummary(String(c.summary ?? ''));
    setSkillsText(((c.skills as string[] | undefined) ?? []).join(', '));
    setExperience(((c.experience as ExperienceEntry[] | undefined) ?? []).map((e) => ({ ...e, bullets: e.bullets ?? [] })));
    setEducation(((c.education as EducationEntry[] | undefined) ?? []).map((e) => ({ ...e })));
    setProjects(((c.projects as ResumeProject[] | undefined) ?? []).map((p) => ({ ...p, technologies: p.technologies ?? [] })));
    setCertifications(normalizeCertifications(c.certifications));
    setLanguagesText(((c.languages as string[] | undefined) ?? []).join(', '));
    setHydratedKey(key);
  }, [master.data, master.isError, master.error, activeProfileId, hydratedKey]);

  const switchProfile = useMutation({
    mutationFn: (pid: string) => api.activateProfile(pid),
    onSuccess: (p) => {
      setStoreActiveProfile(p);
      setHydratedKey('');
      setTailored(null);
      setMsg(t('resume.switchedProfile', { name: p.name }));
      void qc.invalidateQueries();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('resume.switchProfileFailed')),
  });

  const save = useMutation({
    mutationFn: () => {
      // Spread the stored content FIRST, then apply the edited fields.
      const content: Record<string, unknown> = { ...(master.data?.content ?? {}) };
      const setOrDelete = (k: string, v: string) => {
        if (v.trim()) content[k] = v.trim();
        else delete content[k];
      };
      setOrDelete('fullName', fullName);
      setOrDelete('email', email);
      setOrDelete('phone', phone);
      setOrDelete('location', location);
      setOrDelete('linkedin', linkedin);
      setOrDelete('github', github);
      setOrDelete('portfolio', portfolio);
      setOrDelete('headline', headline);
      content.summary = summary;
      content.skills = skillsText.split(',').map((s) => s.trim()).filter(Boolean);
      content.experience = experience;
      content.education = education;
      content.projects = projects.filter((p) => p.name.trim() || p.description?.trim());
      content.certifications = normalizeCertifications(certifications);
      content.languages = languagesText.split(',').map((s) => s.trim()).filter(Boolean);
      return api.updateMasterResume(content, activeProfileId ? { profileId: activeProfileId } : undefined);
    },
    onSuccess: () => {
      setMsg(t('resume.masterSaved'));
      setHydratedKey('');
      void qc.invalidateQueries({ queryKey: ['master-resume'] });
      void qc.invalidateQueries({ queryKey: ['profiles'] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('resume.saveFailed')),
  });

  const saveMasterCoverMut = useMutation({
    mutationFn: () => {
      const trimmed = masterCoverText.trim();
      const paragraphs = trimmed.split(/\n\s*\n/).map((p) => p.trim()).filter(Boolean);
      return api.saveMasterCoverLetter({ body: trimmed, text: trimmed, paragraphs }, activeProfileId);
    },
    onSuccess: () => {
      setMasterCoverMsg(t('resume.masterCoverSaved'));
      setMasterCoverHydratedKey('');
      void qc.invalidateQueries({ queryKey: ['master-cover-letter'] });
      void qc.invalidateQueries({ queryKey: ['cover-letters'] });
    },
    onError: (e) => setMasterCoverMsg(e instanceof ApiError ? e.message : t('resume.saveFailed')),
  });
  const generateMasterCoverMut = useMutation({
    mutationFn: () =>
      api.generateMasterCoverLetter({
        notes: '',
        ...(activeProfileId ? { profileId: activeProfileId } : {}),
      }),
    onMutate: () => {
      setMasterCoverMsg('');
    },
    onSuccess: (res) => {
      const generated = coverLetterToPlainText(res.coverLetter?.content) || res.content;
      setMasterCoverText(generated);
      setMasterCoverMsg(t('resume.masterCoverGenerated'));
    },
    onError: (e) => setMasterCoverMsg(e instanceof ApiError ? e.message : t('resume.masterCoverGenerateFailed')),
  });
  const approveMaster = useMutation({
    mutationFn: (resumeId: string) => api.approveResume(resumeId),
    onSuccess: () => {
      setMsg(t('resume.masterApproved'));
      setHydratedKey('');
      void qc.invalidateQueries({ queryKey: ['master-resume'] });
      void qc.invalidateQueries({ queryKey: ['profiles'] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('resume.approvalFailed')),
  });
  const jobs = useQuery({ queryKey: ['jobs-for-tailor'], queryFn: () => api.searchJobs({ limit: 20 }), retry: false });
  const selectedJob = (jobs.data?.items ?? []).find((j) => j.id === jobId) ?? null;
  const tailor = useMutation({
    mutationFn: async () => {
      tailorAbortRef.current?.abort();
      const ctrl = new AbortController();
      tailorAbortRef.current = ctrl;
      setTailorStreamError('');
      setTailoredCover(null);
      if (typeof api.streamTailorJob === 'function') {
        setProgressEvent({ stage: 'plan', status: 'running', detail: t('jobs.detail.startingTailor'), progress: 5 });
      } else {
        setProgressEvent(null);
      }
      return runTailorSession(
        {
          jobId,
          profileId: activeProfileId,
          languageMode,
          includeCoverLetter: true,
          masterResume: master.data,
          signal: ctrl.signal,
        },
        (ev) => setProgressEvent(ev),
      );
    },
    onSuccess: (res) => {
      const tailoredDoc = res.tailoredResume;
      setMsg(t('resume.tailoredCreated', { score: tailoredDoc.atsScore ?? '—' }));
      setTailored(tailoredDoc);
      setTailoredCover(res.coverLetter);
      if (res.streamed) {
        modalReturnFocusRef.current = reviewBtnRef.current ?? tailorBtnRef.current;
        setReviewOpen(true);
      }
    },
    onError: (e) => {
      if (e instanceof Error && e.name === 'AbortError') {
        setProgressEvent(null);
        setMsg(t('jobs.detail.tailoringCancelled'));
        return;
      }
      const errMsg = e instanceof ApiError ? e.message : t('jobs.detail.tailoringFailed');
      setTailorStreamError(errMsg);
      setMsg(errMsg);
    },
  });
  const uploadResumeMut = useMutation({
    mutationFn: (file: File) => api.uploadResume(file, activeProfileId),
    onMutate: () => {
      setUploadError('');
      setMsg('');
    },
    onSuccess: (uploaded, file) => {
      setUploadError('');
      setHydratedKey('');
      setMsg(t('resume.importedSuccess', { name: file.name, version: uploaded.version }));
      setSyncExtracted(extractedFieldsFromResumeContent(uploaded.content ?? {}));
      setRecentUploadReadyToSync(true);
      void qc.invalidateQueries({ queryKey: ['master-resume'] });
      void qc.invalidateQueries({ queryKey: ['profiles'] });
    },
    onError: (e) => {
      const errMsg = e instanceof ApiError ? e.message : t('resume.importFailed');
      setUploadError(errMsg);
    },
  });
  const deleteDocMut = useMutation({
    mutationFn: (docId: string) => api.deleteDocument(docId),
    onSuccess: (_res, docId) => {
      setConfirmDeleteDocId(null);
      if (tailored?.id === docId) setTailored(null);
      setMsg(t('resume.documentDeleted'));
      void qc.invalidateQueries({ queryKey: ['resumes'] });
      if (master.data?.id === docId) {
        setHydratedKey('');
        void qc.invalidateQueries({ queryKey: ['master-resume'] });
      }
    },
    onError: (e) => {
      setConfirmDeleteDocId(null);
      setMsg(e instanceof ApiError ? e.message : t('resume.deleteDocumentFailed'));
    },
  });

  async function handleDownload(documentId: string, format: 'pdf' | 'docx', fallbackName: string, keyPrefix: string) {
    const key = `${keyPrefix}-${format}`;
    setDownloadingKey(key);
    setDownloadError('');
    try {
      await api.downloadDocument(documentId, format, fallbackName);
    } catch (e) {
      setDownloadError(e instanceof ApiError ? e.message : t('resume.downloadFailed', { format: format.toUpperCase() }));
    } finally {
      setDownloadingKey(null);
    }
  }
  const latestTailoredAts = (savedResumesQ.data ?? [])
    .filter((r) => r.kind === 'tailored' && typeof r.atsScore === 'number')
    .sort((a, b) => (b.version ?? 0) - (a.version ?? 0))[0]?.atsScore ?? null;
  const ats = tailored?.atsScore ?? latestTailoredAts ?? master.data?.atsScore ?? null;

  const updateExperience = (i: number, patch: Partial<ExperienceEntry>) =>
    setExperience((xs) => xs.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const updateEducation = (i: number, patch: Partial<EducationEntry>) =>
    setEducation((xs) => xs.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const updateProject = (i: number, patch: Partial<ResumeProject>) =>
    setProjects((xs) => xs.map((x, j) => (j === i ? { ...x, ...patch } : x)));
  const updateCertification = (i: number, patch: Partial<ResumeCertification>) =>
    setCertifications((xs) => xs.map((x, j) => (j === i ? { ...x, ...patch } : x)));

  if (master.isError && master.error instanceof ApiError && master.error.code === 'BACKEND_UNAVAILABLE') return <BackendOffline onRetry={() => void master.refetch()} />;
  return (
    <div>
      <h1 className="text-2xl font-bold text-ink">{t('resume.title')}</h1>
      <p className="mt-1 text-sm text-muted">
        {t('resume.subtitle')}{activeProfile ? ` (${activeProfile.name})` : ''}
      </p>
      {profilesQ.data && profilesQ.data.length > 1 && (
        <div className="mt-3 max-w-xs">
          <label htmlFor="resume-profile-select" className="text-sm font-semibold text-ink">{t('resume.careerProfileLabel')}</label>
          <select
            id="resume-profile-select"
            className="input mt-1"
            disabled={switchProfile.isPending}
            value={activeProfileId ?? ''}
            onChange={(e) => switchProfile.mutate(e.target.value)}
          >
            {profilesQ.data.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}{p.hasMasterResume ? ` (v${p.masterResumeVersion})` : ` (${t('resume.noResumeYetTag')})`}
              </option>
            ))}
          </select>
        </div>
      )}
      {msg && <p role="status" className="mt-3 text-sm font-semibold">{msg}</p>}
      {downloadError && <p role="alert" className="mt-2 text-sm font-semibold" style={{ color: 'var(--color-error)' }}>{downloadError}</p>}

      <div className="mt-6 grid gap-6 lg:grid-cols-2">
        <section className="card p-5" aria-labelledby="master">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 id="master" className="text-lg font-semibold text-ink">{t('resume.masterHeading')} {master.data ? `(v${master.data.version} · ${master.data.approved ? t('resume.approvedTag') : t('resume.notApprovedTag')})` : ''}</h2>
            <button
              ref={builderBtnRef}
              type="button"
              className="btn-secondary text-xs"
              onClick={() => setBuilderOpen(true)}
            >
              {t('resume.masterBuilder.openButton')}
            </button>
          </div>
          {master.isPending ? <p role="status">{t('common.loading')}</p> : master.data ? (
            <div className="mt-2 flex flex-wrap items-center justify-between gap-2">
              <p className="text-sm text-muted">{t('resume.editingValuesNote')}</p>
              <div className="flex flex-wrap items-center gap-2">
                {!master.data.approved && typeof api.approveResume === 'function' && (
                  <button type="button" className="btn-secondary" disabled={approveMaster.isPending} onClick={() => approveMaster.mutate(master.data!.id)}>
                    {approveMaster.isPending ? t('resume.approving') : t('resume.approveVersion')}
                  </button>
                )}
                {typeof api.downloadDocument === 'function' && (
                  <>
                    <button
                      type="button"
                      className="btn-soft text-xs"
                      disabled={downloadingKey !== null}
                      onClick={() => void handleDownload(master.data!.id, 'pdf', `master-resume-v${master.data!.version}.pdf`, 'master')}
                    >
                      {downloadingKey === 'master-pdf' ? t('resume.downloading') : t('resume.downloadPdf')}
                    </button>
                    <button
                      type="button"
                      className="btn-soft text-xs"
                      disabled={downloadingKey !== null}
                      onClick={() => void handleDownload(master.data!.id, 'docx', `master-resume-v${master.data!.version}.docx`, 'master')}
                    >
                      {downloadingKey === 'master-docx' ? t('resume.downloading') : t('resume.downloadDocx')}
                    </button>
                  </>
                )}
              </div>
            </div>
          ) : <EmptyState flat title={t('resume.noMasterTitle')} body={t('resume.noMasterBody')} />}

          <div className="mt-4 rounded-lg border border-border p-3" style={{ background: 'var(--color-surface-muted)' }}>
            <label htmlFor="resume-upload-input" className="block text-sm font-semibold text-ink">
              {t('resume.importLabel')}
            </label>
            <p className="mt-0.5 text-xs text-muted">
              {t('resume.importHint')}
            </p>
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <input
                id="resume-upload-input"
                type="file"
                accept=".pdf,.docx,.txt,.md"
                disabled={uploadResumeMut.isPending}
                className="block w-full max-w-sm text-xs text-ink file:me-3 file:rounded-lg file:border file:border-border file:bg-surface file:px-3 file:py-1.5 file:text-xs file:font-semibold file:text-ink"
                onChange={(e) => {
                  const file = e.target.files?.[0];
                  if (file) uploadResumeMut.mutate(file);
                  e.target.value = '';
                }}
              />
              {uploadResumeMut.isPending && <span role="status" className="text-xs text-muted">{t('resume.importing')}</span>}
            </div>
            {uploadError && (
              <p role="alert" className="mt-2 text-xs font-semibold" style={{ color: 'var(--color-error)' }}>
                {uploadError}
              </p>
            )}
            {(recentUploadReadyToSync || master.data) && typeof api.updateProfile === 'function' && (
              <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t border-border pt-2.5">
                <span className="text-xs text-muted">{t('profileImport.syncFromResumeHint')}</span>
                <button
                  type="button"
                  className="btn-soft text-xs"
                  onClick={() => {
                    if (!syncExtracted && master.data) {
                      setSyncExtracted(extractedFieldsFromResumeContent(master.data.content));
                    }
                    setSyncModalOpen(true);
                  }}
                >
                  {t('profileImport.syncToProfileButton')}
                </button>
              </div>
            )}
          </div>

          <details className="mt-4 rounded-lg border border-border p-3">
            <summary className="cursor-pointer text-sm font-semibold text-ink">{t('resume.contactHeaderHeading')}</summary>
            <div className="mt-3 grid gap-2.5 sm:grid-cols-2">
              <div>
                <label htmlFor="res-fullname" className="block text-xs font-semibold text-ink">{t('profileImport.fields.fullName')}</label>
                <input id="res-fullname" className="input mt-1" value={fullName} onChange={(e) => setFullName(e.target.value)} />
              </div>
              <div>
                <label htmlFor="res-email" className="block text-xs font-semibold text-ink">{t('resume.emailLabel')}</label>
                <input id="res-email" dir="ltr" type="email" className="input mt-1" value={email} onChange={(e) => setEmail(e.target.value)} />
              </div>
              <div>
                <label htmlFor="res-phone" className="block text-xs font-semibold text-ink">{t('profileImport.fields.phone')}</label>
                <input id="res-phone" dir="ltr" type="tel" className="input mt-1" value={phone} onChange={(e) => setPhone(e.target.value)} />
              </div>
              <div>
                <label htmlFor="res-location" className="block text-xs font-semibold text-ink">{t('profileImport.fields.location')}</label>
                <input id="res-location" className="input mt-1" value={location} onChange={(e) => setLocation(e.target.value)} />
              </div>
              <div>
                <label htmlFor="res-linkedin" className="block text-xs font-semibold text-ink">{t('profileImport.fields.linkedinUrl')}</label>
                <input id="res-linkedin" dir="ltr" type="url" className="input mt-1" value={linkedin} onChange={(e) => setLinkedin(e.target.value)} />
              </div>
              <div>
                <label htmlFor="res-github" className="block text-xs font-semibold text-ink">{t('resume.githubLabel')}</label>
                <input id="res-github" dir="ltr" type="url" className="input mt-1" value={github} onChange={(e) => setGithub(e.target.value)} />
              </div>
              <div className="sm:col-span-2">
                <label htmlFor="res-portfolio" className="block text-xs font-semibold text-ink">{t('profileImport.fields.portfolioUrl')}</label>
                <input id="res-portfolio" dir="ltr" type="url" className="input mt-1" value={portfolio} onChange={(e) => setPortfolio(e.target.value)} />
              </div>
            </div>
          </details>

          <label htmlFor="headline" className="mt-4 block text-sm font-semibold text-ink">{t('resume.headlineLabel')}</label>
          <input id="headline" className="input mt-1" value={headline} onChange={(e) => setHeadline(e.target.value)} placeholder={t('resume.headlinePlaceholder')} />

          <label htmlFor="summary" className="mt-3 block text-sm font-semibold text-ink">{t('resume.summaryLabel')}</label>
          <textarea id="summary" className="input mt-1" rows={4} value={summary} onChange={(e) => setSummary(e.target.value)} placeholder={t('resume.summaryPlaceholder')} />

          <label htmlFor="skills" className="mt-3 block text-sm font-semibold text-ink">{t('resume.skillsLabel')}</label>
          <input id="skills" className="input mt-1" value={skillsText} onChange={(e) => setSkillsText(e.target.value)} placeholder={t('resume.skillsPlaceholder')} />

          <h3 className="mt-5 text-base font-semibold text-ink">{t('resume.experienceHeading')}</h3>
          {experience.length === 0 && <p className="mt-1 text-sm text-muted">{t('resume.noExperienceYet')}</p>}
          {experience.map((e, i) => (
            <fieldset key={i} className="mt-3 rounded border p-3" style={{ borderColor: 'var(--color-border)' }}>
              <legend className="px-1 text-sm font-semibold text-ink">{t('resume.experienceHeading')} {i + 1}</legend>
              <label htmlFor={`exp-role-${i}`} className="block text-sm font-semibold text-ink">{t('resume.roleLabel')}</label>
              <input id={`exp-role-${i}`} className="input mt-1" value={e.role} onChange={(ev) => updateExperience(i, { role: ev.target.value })} />
              <label htmlFor={`exp-company-${i}`} className="mt-2 block text-sm font-semibold text-ink">{t('resume.companyLabel')}</label>
              <input id={`exp-company-${i}`} className="input mt-1" value={e.company} onChange={(ev) => updateExperience(i, { company: ev.target.value })} />
              <div className="mt-2 grid grid-cols-2 gap-2">
                <div>
                  <label htmlFor={`exp-start-${i}`} className="block text-sm font-semibold text-ink">{t('resume.startLabel')}</label>
                  <input id={`exp-start-${i}`} className="input mt-1" value={e.start} onChange={(ev) => updateExperience(i, { start: ev.target.value })} placeholder="2022" />
                </div>
                <div>
                  <label htmlFor={`exp-end-${i}`} className="block text-sm font-semibold text-ink">{t('resume.endLabel')}</label>
                  <input id={`exp-end-${i}`} className="input mt-1" value={e.end ?? ''} onChange={(ev) => updateExperience(i, { end: ev.target.value })} placeholder={t('resume.presentPlaceholder')} />
                </div>
              </div>
              <label htmlFor={`exp-bullets-${i}`} className="mt-2 block text-sm font-semibold text-ink">{t('resume.highlightsLabel')}</label>
              <textarea id={`exp-bullets-${i}`} className="input mt-1" rows={3} value={(e.bullets ?? []).join('\n')} onChange={(ev) => updateExperience(i, { bullets: ev.target.value.split('\n').map((s) => s.trim()).filter(Boolean) })} />
              <button type="button" className="btn-secondary mt-2" onClick={() => setExperience((xs) => xs.filter((_, j) => j !== i))}>{t('resume.removeExperience')}</button>
            </fieldset>
          ))}
          <button type="button" className="btn-secondary mt-3" onClick={() => setExperience((xs) => [...xs, { ...EMPTY_EXPERIENCE }])}>{t('resume.addExperience')}</button>

          <h3 className="mt-5 text-base font-semibold text-ink">{t('resume.educationHeading')}</h3>
          {education.length === 0 && <p className="mt-1 text-sm text-muted">{t('resume.noEducationYet')}</p>}
          {education.map((e, i) => (
            <fieldset key={i} className="mt-3 rounded border p-3" style={{ borderColor: 'var(--color-border)' }}>
              <legend className="px-1 text-sm font-semibold text-ink">{t('resume.educationHeading')} {i + 1}</legend>
              <label htmlFor={`edu-qual-${i}`} className="block text-sm font-semibold text-ink">{t('resume.qualificationLabel')}</label>
              <input id={`edu-qual-${i}`} className="input mt-1" value={e.qualification} onChange={(ev) => updateEducation(i, { qualification: ev.target.value })} />
              <label htmlFor={`edu-inst-${i}`} className="mt-2 block text-sm font-semibold text-ink">{t('resume.institutionLabel')}</label>
              <input id={`edu-inst-${i}`} className="input mt-1" value={e.institution} onChange={(ev) => updateEducation(i, { institution: ev.target.value })} />
              <label htmlFor={`edu-year-${i}`} className="mt-2 block text-sm font-semibold text-ink">{t('resume.yearLabel')}</label>
              <input id={`edu-year-${i}`} className="input mt-1" value={e.year ?? ''} onChange={(ev) => updateEducation(i, { year: ev.target.value })} placeholder="2020" />
              <button type="button" className="btn-secondary mt-2" onClick={() => setEducation((xs) => xs.filter((_, j) => j !== i))}>{t('resume.removeEducation')}</button>
            </fieldset>
          ))}
          <button type="button" className="btn-secondary mt-3" onClick={() => setEducation((xs) => [...xs, { ...EMPTY_EDUCATION }])}>{t('resume.addEducation')}</button>

          <h3 className="mt-5 text-base font-semibold text-ink">{t('resume.projectsHeading')}</h3>
          {projects.length === 0 && <p className="mt-1 text-sm text-muted">{t('resume.noProjectsYet')}</p>}
          {projects.map((p, i) => (
            <fieldset key={i} className="mt-3 rounded border p-3" style={{ borderColor: 'var(--color-border)' }}>
              <legend className="px-1 text-sm font-semibold text-ink">{t('resume.projectsHeading')} {i + 1}</legend>
              <label htmlFor={`proj-name-${i}`} className="block text-sm font-semibold text-ink">{t('resume.projectNameLabel')}</label>
              <input id={`proj-name-${i}`} className="input mt-1" value={p.name} onChange={(ev) => updateProject(i, { name: ev.target.value })} />
              <label htmlFor={`proj-desc-${i}`} className="mt-2 block text-sm font-semibold text-ink">{t('resume.projectDescLabel')}</label>
              <textarea id={`proj-desc-${i}`} className="input mt-1" rows={2} value={p.description ?? ''} onChange={(ev) => updateProject(i, { description: ev.target.value })} />
              <div className="mt-2 grid gap-2 sm:grid-cols-2">
                <div>
                  <label htmlFor={`proj-url-${i}`} className="block text-sm font-semibold text-ink">{t('resume.projectUrlLabel')}</label>
                  <input id={`proj-url-${i}`} dir="ltr" type="url" className="input mt-1" value={p.url ?? ''} onChange={(ev) => updateProject(i, { url: ev.target.value })} />
                </div>
                <div>
                  <label htmlFor={`proj-tech-${i}`} className="block text-sm font-semibold text-ink">{t('resume.projectTechLabel')}</label>
                  <input id={`proj-tech-${i}`} className="input mt-1" value={(p.technologies ?? []).join(', ')} onChange={(ev) => updateProject(i, { technologies: ev.target.value.split(',').map((s) => s.trim()).filter(Boolean) })} />
                </div>
              </div>
              <button type="button" className="btn-secondary mt-2" onClick={() => setProjects((xs) => xs.filter((_, j) => j !== i))}>{t('resume.removeProject')}</button>
            </fieldset>
          ))}
          <button type="button" className="btn-secondary mt-3" onClick={() => setProjects((xs) => [...xs, { ...EMPTY_PROJECT }])}>{t('resume.addProject')}</button>

          <h3 className="mt-5 text-base font-semibold text-ink">{t('resume.certificationsHeading')}</h3>
          {certifications.length === 0 && <p className="mt-1 text-sm text-muted">{t('resume.noCertificationsYet')}</p>}
          {certifications.map((cert, i) => (
            <fieldset key={i} className="mt-3 rounded border p-3" style={{ borderColor: 'var(--color-border)' }}>
              <legend className="px-1 text-sm font-semibold text-ink">{t('resume.certificationsHeading')} {i + 1}</legend>
              <label htmlFor={`cert-name-${i}`} className="block text-sm font-semibold text-ink">{t('resume.certNameLabel')}</label>
              <input id={`cert-name-${i}`} className="input mt-1" value={cert.name} onChange={(ev) => updateCertification(i, { name: ev.target.value })} />
              <div className="mt-2 grid gap-2 sm:grid-cols-2">
                <div>
                  <label htmlFor={`cert-issuer-${i}`} className="block text-sm font-semibold text-ink">{t('resume.certIssuerLabel')}</label>
                  <input id={`cert-issuer-${i}`} className="input mt-1" value={cert.issuer ?? ''} onChange={(ev) => updateCertification(i, { issuer: ev.target.value })} />
                </div>
                <div>
                  <label htmlFor={`cert-year-${i}`} className="block text-sm font-semibold text-ink">{t('resume.yearLabel')}</label>
                  <input id={`cert-year-${i}`} className="input mt-1" value={cert.year ?? ''} onChange={(ev) => updateCertification(i, { year: ev.target.value })} />
                </div>
              </div>
              <button type="button" className="btn-secondary mt-2" onClick={() => setCertifications((xs) => xs.filter((_, j) => j !== i))}>{t('resume.removeCertification')}</button>
            </fieldset>
          ))}
          <button type="button" className="btn-secondary mt-3" onClick={() => setCertifications((xs) => [...xs, { ...EMPTY_CERTIFICATION }])}>{t('resume.addCertification')}</button>

          <label htmlFor="res-languages" className="mt-5 block text-sm font-semibold text-ink">{t('resume.languagesHeading')}</label>
          <input id="res-languages" className="input mt-1" value={languagesText} onChange={(e) => setLanguagesText(e.target.value)} placeholder={t('resume.languagesPlaceholder')} />

          <div className="mt-6 border-t border-border pt-4">
            <button type="button" className="btn-primary" onClick={() => save.mutate()} disabled={save.isPending}>{t('resume.saveMaster')}</button>
          </div>
        </section>

        <section className="card p-5" aria-labelledby="ats">
          <h2 id="ats" className="text-lg font-semibold text-ink">{t('resume.atsScoreHeading')}</h2>
          {ats == null ? <p className="mt-2 text-sm">{t('resume.noAtsScore')}</p> : (
            <>
              <p className="mt-2 text-3xl font-bold text-ink">{ats}<span className="text-base font-normal text-muted"> / 100</span></p>
              <details className="mt-2 text-sm text-muted">
                <summary className="cursor-pointer font-semibold text-ink">{t('resume.howAtsCalculated')}</summary>
                <p className="mt-1">{t('resume.howAtsCalculatedBody')}</p>
              </details>
            </>
          )}
          <h2 className="mt-6 text-lg font-semibold text-ink">{t('resume.tailorForJobHeading')}</h2>
          <label htmlFor="tailor-job" className="mt-2 block text-sm font-semibold text-ink">{t('resume.jobLabel')}</label>
          <select id="tailor-job" className="input mt-1" value={jobId} onChange={(e) => setJobId(e.target.value)}>
            <option value="">{t('resume.chooseJob')}</option>
            {(jobs.data?.items ?? []).map((j) => (
              <option key={j.id} value={j.id}>{j.title} — {j.company}</option>
            ))}
          </select>
          {jobs.data && jobs.data.items.length === 0 && <p className="mt-1 text-sm text-muted">{t('resume.noJobsFoundHint')}</p>}
          <label htmlFor="tailor-language-mode" className="mt-3 block text-sm font-semibold text-ink">{t('resume.languageModeLabel')}</label>
          <select
            id="tailor-language-mode"
            className="input mt-1"
            value={languageMode}
            onChange={(e) => setLanguageMode(e.target.value as TailorLanguageMode)}
          >
            <option value="auto">{t('resume.languageModes.auto')}</option>
            <option value="job">{t('resume.languageModes.job')}</option>
            <option value="master">{t('resume.languageModes.master')}</option>
            <option value="en">{t('jobs.languages.en')}</option>
            <option value="de">{t('jobs.languages.de')}</option>
            <option value="fr">{t('jobs.languages.fr')}</option>
            <option value="es">{t('jobs.languages.es')}</option>
            <option value="ar">{t('jobs.languages.ar')}</option>
          </select>
          <button
            ref={tailorBtnRef}
            type="button"
            className="btn-secondary mt-3 min-h-touch"
            disabled={!jobId.trim() || tailor.isPending}
            onClick={() => tailor.mutate()}
          >
            {tailor.isPending ? t('resume.tailoring') : t('resume.tailorButton')}
          </button>
          {(progressEvent || tailorStreamError) && (
            <div className="mt-4">
              <TailoringProgressView
                event={progressEvent}
                error={tailorStreamError || null}
                jobLabel={selectedJob ? `${selectedJob.title} — ${selectedJob.company}` : undefined}
                onRetry={() => tailor.mutate()}
                onClose={() => {
                  setProgressEvent(null);
                  setTailorStreamError('');
                }}
                onCancel={tailor.isPending ? () => tailorAbortRef.current?.abort() : undefined}
                onRunInBackground={tailor.isPending ? () => setProgressEvent(null) : undefined}
              />
            </div>
          )}
          {tailored && (
            <div className="mt-5" data-testid="tailored-resume-section">
              <ResumePreview content={tailored.content} title={`${t('resume.tailoredResumeTitle')}${tailored.content.tailored_for ? ` — ${String(tailored.content.tailored_for)}` : ''}`} />
              <div className="mt-3 flex flex-wrap items-center gap-2">
                <button
                  ref={reviewBtnRef}
                  type="button"
                  className="btn-primary min-h-touch text-xs"
                  onClick={() => {
                    modalReturnFocusRef.current = reviewBtnRef.current;
                    setReviewOpen(true);
                  }}
                >
                  {t('resume.reviewExportPack')}
                </button>
                {typeof api.downloadDocument === 'function' && (
                  <>
                    <button
                      type="button"
                      className="btn-secondary min-h-touch text-xs"
                      disabled={downloadingKey !== null}
                      onClick={() => void handleDownload(tailored.id, 'pdf', `tailored-resume-${tailored.id}.pdf`, 'tailored')}
                    >
                      {downloadingKey === 'tailored-pdf' ? t('resume.downloading') : t('resume.downloadPdf')}
                    </button>
                    <button
                      type="button"
                      className="btn-secondary min-h-touch text-xs"
                      disabled={downloadingKey !== null}
                      onClick={() => void handleDownload(tailored.id, 'docx', `tailored-resume-${tailored.id}.docx`, 'tailored')}
                    >
                      {downloadingKey === 'tailored-docx' ? t('resume.downloading') : t('resume.downloadDocx')}
                    </button>
                  </>
                )}
                {typeof api.deleteDocument === 'function' && (
                  confirmDeleteDocId === tailored.id ? (
                    <>
                      <button
                        type="button"
                        className="btn-primary min-h-touch text-xs"
                        disabled={deleteDocMut.isPending}
                        onClick={() => deleteDocMut.mutate(tailored.id)}
                      >
                        {deleteDocMut.isPending ? t('resume.deletingDocument') : t('resume.confirmDeleteDocument')}
                      </button>
                      <button
                        type="button"
                        className="btn-ghost min-h-touch text-xs"
                        disabled={deleteDocMut.isPending}
                        onClick={() => setConfirmDeleteDocId(null)}
                      >
                        {t('common.cancel')}
                      </button>
                    </>
                  ) : (
                    <button
                      type="button"
                      className="btn-ghost min-h-touch text-xs"
                      onClick={() => setConfirmDeleteDocId(tailored.id)}
                    >
                      {t('resume.deleteDocument')}
                    </button>
                  )
                )}
              </div>
            </div>
          )}
          {tailored?.diffVsMaster && tailored.diffVsMaster.length > 0 && (
            <div className="mt-4"><h3 className="font-semibold text-ink">{t('resume.diffHeading')}</h3>
              <ul className="mt-2 space-y-2 text-sm">{tailored.diffVsMaster.map((d, i) => (
                // A diff row with no "before" value renders no arrow:
                // "Highlighted skills: → python…" was an empty arrow.
                <li key={i}><strong>{diffLabel(d.field, t)}:</strong> {d.before ? (<><span className="line-through">{d.before}</span> → {d.after}</>) : d.after}</li>))}</ul>
            </div>
          )}
        </section>
      </div>

      {savedResumesQ.data && savedResumesQ.data.length > 0 && (
        <section className="card mt-6 p-5" aria-labelledby="saved-versions">
          <h2 id="saved-versions" className="text-lg font-semibold text-ink">{t('resume.savedVersionsHeading')}</h2>
          <ul className="mt-3 divide-y border-t border-subtle">
            {savedResumesQ.data.map((doc) => {
              const docLabel = `${doc.kind === 'master' ? t('resume.masterLabel') : t('resume.tailoredLabel')} ${t('resume.versionLabel', { version: doc.version })}`;
              return (
              <li key={doc.id} className="flex flex-wrap items-center justify-between gap-2 py-2.5 text-sm">
                <div className="min-w-0 flex-1">
                  <span className="font-semibold text-ink">
                    {docLabel}
                  </span>
                  {doc.atsScore != null && (
                    <span className="ms-2 text-xs text-muted">{t('resume.atsShortLabel', { score: doc.atsScore })}</span>
                  )}
                </div>
                <div className="flex shrink-0 flex-wrap items-center gap-2">
                  <button
                    type="button"
                    className="btn-soft px-2.5 py-1 text-xs"
                    aria-label={`${t('resume.previewButton')} ${docLabel}`}
                    onClick={() => {
                      if (doc.kind === 'tailored') {
                        setTailored(doc as unknown as TailoredResume);
                        document.getElementById('tailored-resume-section')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
                      } else {
                        document.getElementById('preview')?.scrollIntoView?.({ behavior: 'smooth', block: 'start' });
                      }
                    }}
                  >
                    {t('resume.previewButton')}
                  </button>
                  {typeof api.downloadDocument === 'function' && (
                    <>
                      <button
                        type="button"
                        className="btn-soft px-2.5 py-1 text-xs"
                        disabled={downloadingKey !== null}
                        aria-label={`${t('resume.downloadPdf')} ${docLabel}`}
                        onClick={() => void handleDownload(doc.id, 'pdf', `${doc.kind === 'master' ? 'master-resume' : 'tailored-resume'}-${doc.id}.pdf`, `saved-${doc.id}`)}
                      >
                        {downloadingKey === `saved-${doc.id}-pdf` ? t('resume.downloading') : t('resume.downloadPdf')}
                      </button>
                      <button
                        type="button"
                        className="btn-soft px-2.5 py-1 text-xs"
                        disabled={downloadingKey !== null}
                        aria-label={`${t('resume.downloadDocx')} ${docLabel}`}
                        onClick={() => void handleDownload(doc.id, 'docx', `${doc.kind === 'master' ? 'master-resume' : 'tailored-resume'}-${doc.id}.docx`, `saved-${doc.id}`)}
                      >
                        {downloadingKey === `saved-${doc.id}-docx` ? t('resume.downloading') : t('resume.downloadDocx')}
                      </button>
                    </>
                  )}
                  {typeof api.deleteDocument === 'function' && (
                    confirmDeleteDocId === doc.id ? (
                      <>
                        <button
                          type="button"
                          className="btn-primary px-2.5 py-1 text-xs"
                          disabled={deleteDocMut.isPending}
                          onClick={() => deleteDocMut.mutate(doc.id)}
                        >
                          {deleteDocMut.isPending ? t('resume.deletingDocument') : t('resume.confirmDeleteDocument')}
                        </button>
                        <button
                          type="button"
                          className="btn-ghost px-2.5 py-1 text-xs"
                          disabled={deleteDocMut.isPending}
                          onClick={() => setConfirmDeleteDocId(null)}
                        >
                          {t('common.cancel')}
                        </button>
                      </>
                    ) : (
                      <button
                        type="button"
                        className="btn-ghost px-2.5 py-1 text-xs"
                        aria-label={`${t('resume.deleteDocument')} ${doc.kind === 'master' ? t('resume.masterLabel') : t('resume.tailoredLabel')} ${t('resume.versionLabel', { version: doc.version })}`}
                        onClick={() => setConfirmDeleteDocId(doc.id)}
                      >
                        {t('resume.deleteDocument')}
                      </button>
                    )
                  )}
                </div>
              </li>
              );
            })}
          </ul>
        </section>
      )}

      {master.data && (
        <section className="card mt-6 p-5" aria-labelledby="preview">
          <h2 id="preview" className="text-lg font-semibold text-ink">{t('resume.previewHeading')}</h2>
          <p className="mt-1 text-sm text-muted">{t('resume.previewBody')}</p>
          <div className="mt-3"><ResumePreview content={master.data.content} /></div>
        </section>
      )}

      <section className="card mt-6 p-5" aria-labelledby="cover">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 id="cover" className="text-lg font-semibold text-ink">
            {t('resume.coverLettersHeading')}
            {masterCoverQ.data ? ` (v${masterCoverQ.data.version})` : ''}
          </h2>
          <div className="flex flex-wrap items-center gap-2">
            {typeof api.generateMasterCoverLetter === 'function' && (
              <button
                type="button"
                className="btn-secondary min-h-touch text-xs"
                disabled={!master.data || generateMasterCoverMut.isPending || saveMasterCoverMut.isPending}
                onClick={() => generateMasterCoverMut.mutate()}
              >
                {generateMasterCoverMut.isPending
                  ? t('resume.masterCoverGenerating')
                  : t('resume.generateMasterCoverButton')}
              </button>
            )}
            {masterCoverText.trim().length > 0 && (
              <button
                type="button"
                className="btn-soft text-xs"
                onClick={async () => {
                  try {
                    await navigator.clipboard.writeText(masterCoverText);
                    setMasterCoverCopied(true);
                    window.setTimeout(() => setMasterCoverCopied(false), 1800);
                  } catch { /* ignore */ }
                }}
              >
                {masterCoverCopied ? t('agent.copied') : t('resume.masterBuilder.copyCoverButton')}
              </button>
            )}
          </div>
        </div>
        <p className="mt-1 text-sm text-muted">{t('resume.coverLettersBody')}</p>
        {typeof api.saveMasterCoverLetter === 'function' && (
          <div className="mt-3 space-y-3">
            <label htmlFor="master-cover-editor" className="sr-only">{t('resume.coverLettersHeading')}</label>
            <textarea
              id="master-cover-editor"
              rows={6}
              className="input"
              value={masterCoverText}
              onChange={(e) => setMasterCoverText(e.target.value)}
              placeholder={t('resume.masterCoverPlaceholder')}
            />
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                className="btn-primary"
                disabled={saveMasterCoverMut.isPending || !masterCoverText.trim()}
                onClick={() => saveMasterCoverMut.mutate()}
              >
                {saveMasterCoverMut.isPending ? t('common.saving') : t('resume.saveMasterCover')}
              </button>
              {masterCoverMsg && <p role="status" className="text-sm font-semibold">{masterCoverMsg}</p>}
            </div>
          </div>
        )}
      </section>

      {tailored && (
        <DocumentReviewModal
          open={reviewOpen}
          onClose={() => setReviewOpen(false)}
          returnFocusRef={modalReturnFocusRef}
          job={selectedJob ? { id: selectedJob.id, title: selectedJob.title, company: selectedJob.company } : null}
          masterResume={master.data}
          tailoredResume={tailored}
          initialCoverLetter={tailoredCover}
          profileId={activeProfileId}
          languageMode={languageMode}
          onTailoredResumeUpdated={(updated) => setTailored(updated)}
          onCoverLetterUpdated={(updated) => setTailoredCover(updated)}
          onUseMaster={master.data ? () => {
            setTailored({
              ...master.data!,
              diffVsMaster: [],
            });
            setReviewOpen(false);
            setMsg(t('resume.reviewModal.usingMasterToast'));
          } : undefined}
        />
      )}
      <ResumeProfileImportModal
        open={syncModalOpen}
        onClose={() => {
          setSyncModalOpen(false);
          setRecentUploadReadyToSync(false);
        }}
        profileId={activeProfileId ?? null}
        currentProfile={activeProfile}
        initialExtracted={syncExtracted}
        showSaveMasterOption={false}
      />
      <MasterBuilderModal
        open={builderOpen}
        onClose={() => setBuilderOpen(false)}
        returnFocusRef={builderBtnRef}
        profileId={activeProfileId}
        onSaved={(kind) => {
          setHydratedKey('');
          if (kind === 'cover') {
            setMasterCoverHydratedKey('');
            setMsg(t('resume.masterCoverSaved'));
          } else {
            setMsg(t('resume.masterBuilder.savedToast'));
          }
          void qc.invalidateQueries({ queryKey: ['master-resume'] });
          void qc.invalidateQueries({ queryKey: ['master-cover-letter'] });
          void qc.invalidateQueries({ queryKey: ['profiles'] });
        }}
      />
    </div>
  );
}
