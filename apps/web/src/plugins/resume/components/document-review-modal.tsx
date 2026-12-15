import { useEffect, useId, useMemo, useRef, useState, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { TFunction } from 'i18next';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import type {
  CoverLetter,
  CoverLetterContent,
  CustomJobDocumentOut,
  GroundingReport,
  RecruiterReviewReport,
  Resume,
  ResumeContent,
  TailoredCoverLetter,
  TailoredResume,
  TailorLanguageMode,
} from '../../../lib/types';
import { DocumentPreviewPane } from './document-preview-pane';
import { ResumePreview } from './resume-preview';
import { UploadDocsDialog } from './upload-docs-dialog';
import { computeLineDiff, resumeContentToLines } from '../utils/line-diff';

export interface DocumentReviewModalProps {
  open: boolean;
  onClose: () => void;
  returnFocusRef?: RefObject<HTMLElement | null>;
  job?: { id: string; title: string; company: string } | null;
  masterResume?: Resume | null;
  tailoredResume: TailoredResume;
  initialCoverLetter?: CoverLetter | TailoredCoverLetter | null;
  profileId?: string;
  languageMode?: TailorLanguageMode;
  onTailoredResumeUpdated?: (updated: TailoredResume) => void;
  onCoverLetterUpdated?: (updated: CoverLetter | TailoredCoverLetter) => void;
  onUseMaster?: () => void;
}

type ReviewTab = 'diff' | 'cover';
type ResumeViewMode = 'diff' | 'linediff' | 'pdf';

function renderJudgeLabel(resume: TailoredResume, t: TFunction): { label: string; bg: string; fg: string } {
  const feedbackObj = typeof resume.judgeFeedback === 'object' && resume.judgeFeedback !== null
    ? (resume.judgeFeedback as Record<string, unknown>)
    : undefined;
  const feedbackStatus = feedbackObj?.judgeStatus ?? feedbackObj?.status;
  const rawStatus = (resume.judgeStatus ?? (typeof feedbackStatus === 'string' ? feedbackStatus : '') ?? '').toLowerCase();
  const score = resume.judgeScore;

  if (rawStatus === 'skipped_cap_reached') {
    return {
      label: t('resume.reviewModal.judgeCapReached'),
      bg: 'var(--color-warning-bg)',
      fg: 'var(--color-warning)',
    };
  }
  if (rawStatus === 'skipped' || (score == null && rawStatus !== 'deterministic' && rawStatus !== 'llm')) {
    return {
      label: t('resume.reviewModal.judgeSkipped'),
      bg: 'var(--color-surface-muted)',
      fg: 'var(--color-muted)',
    };
  }
  if (rawStatus === 'deterministic') {
    return {
      label: score != null
        ? t('resume.reviewModal.judgeDeterministicScored', { score: Math.round(score) })
        : t('resume.reviewModal.judgeDeterministic'),
      bg: 'var(--color-warning-bg)',
      fg: 'var(--color-warning)',
    };
  }
  return {
    label: t('resume.reviewModal.judgeScore', { score: Math.round(score ?? 0) }),
    bg: (score ?? 0) >= 75 ? 'var(--color-success-bg)' : 'var(--color-warning-bg)',
    fg: (score ?? 0) >= 75 ? 'var(--color-success)' : 'var(--color-warning)',
  };
}

function verdictStyle(verdict: string): { bg: string; fg: string } {
  const v = verdict.toUpperCase();
  if (v === 'YES') return { bg: 'var(--color-success-bg)', fg: 'var(--color-success)' };
  if (v === 'NO') return { bg: 'var(--color-error-bg)', fg: 'var(--color-error)' };
  return { bg: 'var(--color-warning-bg)', fg: 'var(--color-warning)' };
}

function formatDiffField(field: string, t: TFunction): string {
  const known = new Set([
    'highlighted_skills', 'gaps', 'missing_skills',
    'summary', 'skills', 'experience', 'education', 'headline',
  ]);
  if (known.has(field)) {
    return t(`resume.reviewModal.diffFields.${field}`);
  }
  return field.replace(/_/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
}

function extractGroundingClaims(report: GroundingReport): Array<{ section?: string; text: string; reason?: string }> {
  const items = [
    ...(Array.isArray(report.strippedClaims) ? report.strippedClaims : []),
    ...(Array.isArray(report.flaggedClaims) ? report.flaggedClaims : []),
  ];
  return items
    .map((entry) => {
      if (typeof entry === 'string') return { text: entry };
      if (entry && typeof entry === 'object') {
        const obj = entry as Record<string, unknown>;
        const text = String(obj.text ?? obj.claim ?? obj.sentence ?? obj.detail ?? '').trim();
        const section = typeof obj.section === 'string' ? obj.section : undefined;
        const reason = typeof obj.reason === 'string' ? obj.reason : undefined;
        return text ? { section, text, reason } : null;
      }
      return null;
    })
    .filter((x): x is { section?: string; text: string; reason?: string } => x !== null);
}

function parseCoverParagraphs(content: CoverLetterContent | Record<string, unknown>): string[] {
  const record = content as Record<string, unknown>;
  if (Array.isArray(record.bodyParagraphs)) {
    return record.bodyParagraphs.map((p) => String(p).trim()).filter(Boolean);
  }
  if (Array.isArray(record.paragraphs)) {
    return record.paragraphs.map((p) => String(p).trim()).filter(Boolean);
  }
  if (typeof record.body === 'string' && record.body.trim()) {
    return record.body.split(/\n\s*\n/).map((p) => p.trim()).filter(Boolean);
  }
  if (typeof record.text === 'string' && record.text.trim()) {
    return record.text.split(/\n\s*\n/).map((p) => p.trim()).filter(Boolean);
  }
  return [];
}

function asTailoredResume(row: Resume): TailoredResume {
  const extra = row as Partial<TailoredResume> & Resume;
  return {
    ...row,
    diffVsMaster: Array.isArray(extra.diffVsMaster) ? extra.diffVsMaster : [],
    atsBefore: extra.atsBefore ?? row.atsScore,
    atsAfter: extra.atsAfter ?? row.atsScore,
    judgeStatus: extra.judgeStatus ?? null,
    qualityReport: extra.qualityReport ?? null,
  };
}

export function DocumentReviewModal({
  open,
  onClose,
  returnFocusRef,
  job,
  masterResume,
  tailoredResume,
  initialCoverLetter,
  profileId,
  languageMode,
  onTailoredResumeUpdated,
  onCoverLetterUpdated,
  onUseMaster,
}: DocumentReviewModalProps) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const titleId = useId();
  const diffTabId = useId();
  const coverTabId = useId();
  const diffPanelId = useId();
  const coverPanelId = useId();
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const uploadButtonRef = useRef<HTMLButtonElement | null>(null);
  const previousActiveRef = useRef<HTMLElement | null>(null);

  const [activeTab, setActiveTab] = useState<ReviewTab>('diff');
  const [viewMode, setViewMode] = useState<ResumeViewMode>('diff');
  const [uploadOpen, setUploadOpen] = useState(false);
  const [actionMsg, setActionMsg] = useState('');
  const [actionErr, setActionErr] = useState('');
  const [downloadingKey, setDownloadingKey] = useState<string | null>(null);
  const [pdfRevision, setPdfRevision] = useState(0);
  const [editingResume, setEditingResume] = useState(false);
  const [editResumeSummary, setEditResumeSummary] = useState('');
  const [editResumeExpBullets, setEditResumeExpBullets] = useState<string[]>([]);
  const [editingCover, setEditingCover] = useState(false);
  const [editCoverSubject, setEditCoverSubject] = useState('');
  const [editCoverGreeting, setEditCoverGreeting] = useState('');
  const [editCoverOpening, setEditCoverOpening] = useState('');
  const [editCoverBody, setEditCoverBody] = useState('');
  const [editCoverClosing, setEditCoverClosing] = useState('');
  const [editCoverSignature, setEditCoverSignature] = useState('');
  const [resumeOverride, setResumeOverride] = useState<{ sourceId: string; resume: TailoredResume } | null>(null);
  const [coverOverride, setCoverOverride] = useState<{ jobId: string; letter: CoverLetter | TailoredCoverLetter } | null>(null);
  const [recruiterOverride, setRecruiterOverride] = useState<{ resumeId: string; report: RecruiterReviewReport } | null>(null);
  const [confirmSelect, setConfirmSelect] = useState<{
    id: string;
    kind: 'resume' | 'cover_letter';
    version: number;
    siblings: number;
  } | null>(null);

  const currentResume = resumeOverride && resumeOverride.sourceId === tailoredResume.id ? resumeOverride.resume : tailoredResume;
  const effectiveJobId = job?.id ?? currentResume.jobId ?? '';

  const resumesQ = useQuery({
    queryKey: ['resumes', profileId ?? 'active', effectiveJobId],
    queryFn: () =>
      api.listResumes({
        ...(profileId ? { profileId } : {}),
        kind: 'tailored',
        jobId: effectiveJobId,
      }),
    retry: false,
    enabled: open && Boolean(effectiveJobId) && typeof api.listResumes === 'function',
  });

  const coverLettersQ = useQuery({
    queryKey: ['cover-letters', profileId ?? 'active', effectiveJobId],
    queryFn: () =>
      api.listCoverLetters({
        ...(profileId ? { profileId } : {}),
        kind: 'tailored',
        ...(effectiveJobId ? { jobId: effectiveJobId } : {}),
      }),
    retry: false,
    enabled: open && Boolean(effectiveJobId) && typeof api.listCoverLetters === 'function',
  });

  const jobResumes = useMemo(() => {
    const items = resumesQ.data ?? [];
    return effectiveJobId ? items.filter((r) => r.kind === 'tailored' && r.jobId === effectiveJobId) : items;
  }, [resumesQ.data, effectiveJobId]);

  const jobCovers = useMemo(() => {
    const items = coverLettersQ.data ?? [];
    return effectiveJobId ? items.filter((c) => c.jobId === effectiveJobId) : items;
  }, [coverLettersQ.data, effectiveJobId]);

  const matchedCoverFromQuery = useMemo(() => {
    const items = coverLettersQ.data ?? [];
    if (!effectiveJobId) return items[0] ?? null;
    return items.find((c) => c.jobId === effectiveJobId) ?? items[0] ?? null;
  }, [coverLettersQ.data, effectiveJobId]);

  const currentCover: CoverLetter | TailoredCoverLetter | null =
    (coverOverride && coverOverride.jobId === effectiveJobId ? coverOverride.letter : null)
    ?? (initialCoverLetter && (!effectiveJobId || !initialCoverLetter.jobId || initialCoverLetter.jobId === effectiveJobId)
      ? initialCoverLetter
      : null)
    ?? matchedCoverFromQuery;

  const recruiterReview = useMemo(() => {
    if (recruiterOverride && recruiterOverride.resumeId === currentResume.id) {
      return recruiterOverride.report;
    }
    const raw = currentResume.recruiterReview;
    if (raw && typeof raw === 'object' && 'trustScore' in raw && 'verdict' in raw) {
      return raw as unknown as RecruiterReviewReport;
    }
    return null;
  }, [recruiterOverride, currentResume.id, currentResume.recruiterReview]);

  const returnFocusRefLatest = useRef(returnFocusRef);

  useEffect(() => {
    returnFocusRefLatest.current = returnFocusRef;
  }, [returnFocusRef]);

  const handleClose = () => {
    onClose();
  };

  useEffect(() => {
    if (!open) return;
    previousActiveRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButtonRef.current?.focus();
    return () => {
      const target = returnFocusRefLatest.current?.current ?? previousActiveRef.current;
      previousActiveRef.current = null;
      if (target && typeof target.focus === 'function') {
        requestAnimationFrame(() => target.focus());
      }
    };
  }, [open]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !uploadOpen) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose, uploadOpen]);

  const approveMut = useMutation({
    mutationFn: () => api.approveResume(currentResume.id),
    onMutate: () => {
      setActionErr('');
      setActionMsg('');
    },
    onSuccess: (updated) => {
      const merged: TailoredResume = {
        ...currentResume,
        ...updated,
        diffVsMaster: currentResume.diffVsMaster,
      };
      setResumeOverride({ sourceId: tailoredResume.id, resume: merged });
      setActionMsg(t('resume.reviewModal.approvedToast'));
      onTailoredResumeUpdated?.(merged);
      void qc.invalidateQueries({ queryKey: ['master-resume'] });
      void qc.invalidateQueries({ queryKey: ['profiles'] });
    },
    onError: (e) => setActionErr(e instanceof ApiError ? e.message : t('resume.reviewModal.approveError')),
  });

  const selectMut = useMutation({
    mutationFn: (vars: {
      id: string;
      kind: 'resume' | 'cover_letter';
      jobId: string;
      version: number;
      pruneOthers: boolean;
    }) => api.selectDocument(vars.id, { pruneOthers: vars.pruneOthers }),
    onMutate: () => {
      setActionErr('');
      setActionMsg('');
      setConfirmSelect(null);
    },
    onSuccess: (_result, vars) => {
      void qc.invalidateQueries({ queryKey: ['resumes'] });
      void qc.invalidateQueries({ queryKey: ['cover-letters'] });
      setActionMsg(t('resume.reviewModal.versionSelectedToast', { version: vars.version }));
      if (vars.kind === 'resume') {
        const source = jobResumes.find((r) => r.id === vars.id);
        const selectedRow: Resume = source
          ? { ...source, selected: true }
          : { ...currentResume, id: vars.id, selected: true };
        const next = asTailoredResume(selectedRow);
        setResumeOverride({ sourceId: tailoredResume.id, resume: next });
        onTailoredResumeUpdated?.(next);
      } else {
        const source = jobCovers.find((c) => c.id === vars.id) ?? (currentCover as CoverLetter | null);
        if (source) {
          const next: CoverLetter = { ...source, id: vars.id, selected: true };
          setCoverOverride({ jobId: effectiveJobId, letter: next });
          onCoverLetterUpdated?.(next);
        }
      }
    },
    onError: (e) => setActionErr(e instanceof ApiError ? e.message : t('resume.reviewModal.selectVersionError')),
  });

  const generateCoverMut = useMutation({
    mutationFn: () => api.tailorCoverLetter(effectiveJobId, currentResume.id, profileId, languageMode),
    onMutate: () => {
      setActionErr('');
      setActionMsg('');
    },
    onSuccess: (letter) => {
      setCoverOverride({ jobId: effectiveJobId, letter });
      setActionMsg(t('resume.reviewModal.coverReadyToast'));
      onCoverLetterUpdated?.(letter);
      void qc.invalidateQueries({ queryKey: ['cover-letters'] });
    },
    onError: (e) => setActionErr(e instanceof ApiError ? e.message : t('resume.reviewModal.coverError')),
  });

  const recruiterMut = useMutation({
    mutationFn: () => api.runRecruiterReview(currentResume.id, effectiveJobId || undefined),
    onMutate: () => {
      setActionErr('');
      setActionMsg('');
    },
    onSuccess: (report) => {
      setRecruiterOverride({ resumeId: currentResume.id, report });
      const merged: TailoredResume = {
        ...currentResume,
        recruiterReview: report as unknown as Record<string, unknown>,
      };
      setResumeOverride({ sourceId: tailoredResume.id, resume: merged });
      onTailoredResumeUpdated?.(merged);
      setActionMsg(t('resume.reviewModal.recruiterRefreshedToast'));
    },
    onError: (e) => setActionErr(e instanceof ApiError ? e.message : t('resume.reviewModal.recruiterError')),
  });

  const saveResumeEditMut = useMutation({
    mutationFn: () => {
      const nextExp = (currentResume.content.experience ?? []).map((exp, idx) => ({
        ...exp,
        bullets: (editResumeExpBullets[idx] ?? '')
          .split('\n')
          .map((s) => s.trim())
          .filter(Boolean),
      }));
      const nextContent: Record<string, unknown> = {
        ...currentResume.content,
        summary: editResumeSummary,
        experience: nextExp,
      };
      return api.updateResume(currentResume.id, nextContent);
    },
    onMutate: () => {
      setActionErr('');
      setActionMsg('');
    },
    onSuccess: (updated) => {
      const merged: TailoredResume = {
        ...currentResume,
        ...updated,
        diffVsMaster: currentResume.diffVsMaster,
      };
      setResumeOverride({ sourceId: tailoredResume.id, resume: merged });
      setEditingResume(false);
      setPdfRevision((r) => r + 1);
      setActionMsg(t('resume.reviewModal.editSavedToast'));
      onTailoredResumeUpdated?.(merged);
      void qc.invalidateQueries({ queryKey: ['resumes'] });
    },
    onError: (e) => setActionErr(e instanceof ApiError ? e.message : t('resume.saveFailed')),
  });

  const saveCoverEditMut = useMutation({
    mutationFn: () => {
      if (!currentCover) throw new Error('No cover letter loaded');
      const bodyParagraphs = editCoverBody
        .split(/\n\s*\n/)
        .map((p) => p.trim())
        .filter(Boolean);
      const nextContent: CoverLetterContent = {
        ...(currentCover.content as CoverLetterContent),
        subject: editCoverSubject.trim() || undefined,
        greeting: editCoverGreeting.trim() || undefined,
        opening: editCoverOpening.trim() || undefined,
        bodyParagraphs,
        paragraphs: bodyParagraphs,
        body: editCoverBody.trim(),
        closing: editCoverClosing.trim() || undefined,
        signature: editCoverSignature.trim() || undefined,
      };
      return api.updateCoverLetter(currentCover.id, nextContent);
    },
    onMutate: () => {
      setActionErr('');
      setActionMsg('');
    },
    onSuccess: (updated) => {
      setCoverOverride({ jobId: effectiveJobId, letter: updated });
      setEditingCover(false);
      setPdfRevision((r) => r + 1);
      setActionMsg(t('resume.reviewModal.coverEditSavedToast'));
      onCoverLetterUpdated?.(updated);
      void qc.invalidateQueries({ queryKey: ['cover-letters'] });
    },
    onError: (e) => setActionErr(e instanceof ApiError ? e.message : t('resume.saveFailed')),
  });

  const lineDiff = useMemo(() => {
    if (!masterResume) return null;
    return computeLineDiff(
      resumeContentToLines(masterResume.content),
      resumeContentToLines(currentResume.content),
    );
  }, [masterResume, currentResume.content]);
  const lineDiffAdded = lineDiff?.filter((l) => l.kind === 'add').length ?? 0;
  const lineDiffRemoved = lineDiff?.filter((l) => l.kind === 'remove').length ?? 0;

  function beginEditResume() {
    setEditResumeSummary(String(currentResume.content.summary ?? ''));
    setEditResumeExpBullets(
      (currentResume.content.experience ?? []).map((e) => (e.bullets ?? []).join('\n')),
    );
    setEditingResume(true);
    setViewMode('diff');
  }

  function beginEditCover() {
    const c = (currentCover?.content ?? {}) as CoverLetterContent & Record<string, unknown>;
    setEditCoverSubject(typeof c.subject === 'string' ? c.subject : '');
    setEditCoverGreeting(typeof c.greeting === 'string' ? c.greeting : '');
    setEditCoverOpening(typeof c.opening === 'string' ? c.opening : '');
    setEditCoverBody(parseCoverParagraphs(c).join('\n\n'));
    setEditCoverClosing(typeof c.closing === 'string' ? c.closing : '');
    setEditCoverSignature(typeof c.signature === 'string' ? c.signature : '');
    setEditingCover(true);
    setViewMode('diff');
  }

  async function handleDownload(documentId: string, format: 'pdf' | 'docx', fallbackName: string, keyPrefix: string) {
    const key = `${keyPrefix}-${format}`;
    setDownloadingKey(key);
    setActionErr('');
    try {
      await api.downloadDocument(documentId, format, fallbackName);
    } catch (e) {
      setActionErr(e instanceof ApiError ? e.message : t('resume.reviewModal.downloadError', { format: format.toUpperCase() }));
    } finally {
      setDownloadingKey(null);
    }
  }

  if (!open) return null;

  const jobHeading = job
    ? `${job.title} — ${job.company}`
    : (typeof currentResume.content.tailored_for === 'string' && currentResume.content.tailored_for)
      ? currentResume.content.tailored_for
      : t('resume.reviewModal.fallbackPack');

  const atsBefore = currentResume.atsBefore;
  const atsAfter = currentResume.atsAfter ?? currentResume.atsScore;
  const atsDeltaText = atsBefore != null && atsAfter != null
    ? t('resume.reviewModal.atsDelta', { before: atsBefore, after: atsAfter })
    : atsAfter != null
      ? t('resume.reviewModal.atsSingle', { score: atsAfter })
      : t('resume.reviewModal.atsEmpty');

  const languageBadge = currentResume.language?.trim().toUpperCase();
  const judgeBadge = renderJudgeLabel(currentResume, t);

  const allDiffs = Array.isArray(currentResume.diffVsMaster) ? currentResume.diffVsMaster : [];
  const gapDiffs = allDiffs.filter((d) => d.field === 'gaps' || d.field === 'missing_skills');
  const changeDiffs = allDiffs.filter((d) => d.field !== 'gaps' && d.field !== 'missing_skills');

  const grounding = currentResume.groundingReport;
  const groundingClaims = grounding ? extractGroundingClaims(grounding) : [];
  const quality = currentResume.qualityReport as Record<string, unknown> | null | undefined;
  const hardIssues = Array.isArray(quality?.hard_issues) ? quality.hard_issues : [];
  const softIssues = Array.isArray(quality?.soft_issues) ? quality.soft_issues : [];

  const coverContent = (currentCover?.content ?? {}) as CoverLetterContent & Record<string, unknown>;
  const coverParagraphs = currentCover ? parseCoverParagraphs(coverContent) : [];

  const renderVersionList = (
    kind: 'resume' | 'cover_letter',
    rows: Array<Resume | CoverLetter>,
  ) => {
    if (rows.length === 0) return null;
    const siblings = rows.length - 1;
    return (
      <div>
        <h4 className="text-sm font-semibold text-ink">
          {kind === 'resume'
            ? t('resume.reviewModal.resumeVersionsHeading')
            : t('resume.reviewModal.coverVersionsHeading')}
        </h4>
        <ul className="mt-2 space-y-2">
          {rows.map((row) => {
            const isSelected = Boolean(row.selected)
              || (kind === 'resume'
                ? row.id === currentResume.id && currentResume.selected === true
                : Boolean(currentCover && row.id === currentCover.id && currentCover.selected === true));
            const atsScore = 'atsScore' in row && typeof row.atsScore === 'number' ? row.atsScore : null;
            const judgeScore = typeof row.judgeScore === 'number' ? row.judgeScore : null;
            const confirming = confirmSelect?.id === row.id;
            return (
              <li
                key={row.id}
                className="flex flex-wrap items-center justify-between gap-2 rounded border p-2.5"
                style={{
                  borderColor: 'var(--color-border)',
                  background: isSelected ? 'var(--color-primary-subtle)' : 'var(--color-surface)',
                }}
              >
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="font-semibold text-ink">
                    {t('resume.reviewModal.versionOptionLabel', { version: row.version })}
                  </span>
                  {atsScore != null && (
                    <span className="text-xs text-muted tabular-nums">
                      {t('resume.reviewModal.atsSingle', { score: atsScore })}
                    </span>
                  )}
                  {judgeScore != null && (
                    <span className="text-xs text-muted tabular-nums">
                      {t('resume.reviewModal.judgeScore', { score: Math.round(judgeScore) })}
                    </span>
                  )}
                  {isSelected && (
                    <span
                      className="rounded px-2 py-0.5 text-xs font-semibold"
                      style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)' }}
                    >
                      {t('resume.reviewModal.selectedBadge')}
                    </span>
                  )}
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    className="btn-secondary min-h-touch text-xs"
                    onClick={() => {
                      if (kind === 'resume') {
                        setResumeOverride({ sourceId: tailoredResume.id, resume: asTailoredResume(row as Resume) });
                        setActiveTab('diff');
                      } else {
                        setCoverOverride({ jobId: effectiveJobId, letter: row as CoverLetter });
                        setActiveTab('cover');
                      }
                      setPdfRevision((r) => r + 1);
                    }}
                  >
                    {t('resume.reviewModal.viewVersion')}
                  </button>
                  {!isSelected && typeof api.selectDocument === 'function' && (
                    <button
                      type="button"
                      className="btn-primary min-h-touch text-xs"
                      disabled={selectMut.isPending}
                      onClick={() => {
                        if (siblings > 0) {
                          setConfirmSelect({ id: row.id, kind, version: row.version, siblings });
                        } else {
                          selectMut.mutate({
                            id: row.id, kind, jobId: effectiveJobId, version: row.version, pruneOthers: false,
                          });
                        }
                      }}
                    >
                      {t('resume.reviewModal.selectVersion')}
                    </button>
                  )}
                </div>
                {confirming && (
                  <div
                    className="w-full rounded border p-2 text-xs"
                    style={{
                      borderColor: 'var(--color-warning)',
                      background: 'var(--color-warning-bg)',
                      color: 'var(--color-warning)',
                    }}
                  >
                    <p role="alert">
                      {t('resume.reviewModal.pruneConfirm', { version: row.version, count: siblings })}
                    </p>
                    <div className="mt-2 flex flex-wrap gap-2">
                      <button
                        type="button"
                        className="btn-primary min-h-touch text-xs"
                        disabled={selectMut.isPending}
                        onClick={() =>
                          selectMut.mutate({
                            id: row.id, kind, jobId: effectiveJobId, version: row.version, pruneOthers: true,
                          })
                        }
                      >
                        {selectMut.isPending
                          ? t('resume.reviewModal.selectingVersion')
                          : t('resume.reviewModal.keepAndDeleteOthers')}
                      </button>
                      <button
                        type="button"
                        className="btn-secondary min-h-touch text-xs"
                        onClick={() => setConfirmSelect(null)}
                      >
                        {t('common.cancel')}
                      </button>
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </div>
    );
  };

  const versionSection = effectiveJobId
    && typeof api.listResumes === 'function'
    && (jobResumes.length > 0 || jobCovers.length > 0) ? (
      <section
        className="rounded border p-4 space-y-3"
        style={{ borderColor: 'var(--color-border)' }}
        aria-label={t('resume.reviewModal.jobVersionsHeading')}
      >
        <h3 className="text-base font-semibold text-ink">{t('resume.reviewModal.jobVersionsHeading')}</h3>
        {renderVersionList('resume', jobResumes)}
        {renderVersionList('cover_letter', jobCovers)}
      </section>
    ) : null;

  const modalContent = (
    <div
      className="fixed inset-0 z-[80] flex items-center justify-center p-3 sm:p-6 overflow-hidden"
      style={{ background: 'var(--color-overlay)' }}
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget) handleClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="document-review-modal"
        className="flex w-full max-w-5xl max-h-[90dvh] flex-col overflow-hidden rounded-lg border shadow-xl"
        style={{
          background: 'var(--color-surface)',
          borderColor: 'var(--color-border)',
          color: 'var(--color-body)',
        }}
      >
        <header
          className="shrink-0 border-b px-4 py-3 sm:px-6"
          style={{ borderColor: 'var(--color-border)', background: 'var(--color-surface)' }}
        >
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <h2 id={titleId} className="text-lg font-bold text-ink">
                {t('resume.reviewModal.title')}
              </h2>
              <p className="mt-0.5 text-sm text-muted break-words">{jobHeading}</p>
            </div>
            <button
              ref={closeButtonRef}
              type="button"
              className="btn-secondary min-h-touch min-w-[44px] shrink-0 text-xs"
              onClick={handleClose}
              aria-label={t('resume.reviewModal.closeAria')}
            >
              {t('resume.reviewModal.close')}
            </button>
          </div>

          <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className="inline-flex items-center rounded border px-2.5 py-1 text-xs font-semibold tabular-nums"
                style={{
                  background: 'var(--color-primary-subtle)',
                  color: 'var(--color-primary)',
                  borderColor: 'var(--color-primary-border)',
                }}
              >
                {atsDeltaText}
              </span>
              {languageBadge && (
                <span
                  className="inline-flex items-center rounded border px-2.5 py-1 text-xs font-semibold uppercase"
                  style={{
                    background: 'var(--color-surface-muted)',
                    color: 'var(--color-ink)',
                    borderColor: 'var(--color-border)',
                  }}
                >
                  {languageBadge}
                </span>
              )}
              <span
                className="inline-flex items-center rounded border px-2.5 py-1 text-xs font-semibold"
                style={{
                  background: judgeBadge.bg,
                  color: judgeBadge.fg,
                  borderColor: 'var(--color-border)',
                }}
              >
                {judgeBadge.label}
              </span>
              {currentResume.approved && (
                <span
                  className="inline-flex items-center rounded border px-2.5 py-1 text-xs font-semibold"
                  style={{
                    background: 'var(--color-success-bg)',
                    color: 'var(--color-success)',
                    borderColor: 'var(--color-border)',
                  }}
                >
                  {t('resume.reviewModal.approvedVersion', { version: currentResume.version })}
                </span>
              )}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              {typeof api.downloadDocument === 'function' && (
                <>
                  <button
                    type="button"
                    className="btn-secondary min-h-touch text-xs"
                    disabled={downloadingKey !== null}
                    onClick={() => void handleDownload(currentResume.id, 'pdf', `tailored-resume-${currentResume.id}.pdf`, 'modal-resume')}
                  >
                    {downloadingKey === 'modal-resume-pdf' ? t('resume.reviewModal.downloading') : t('resume.reviewModal.downloadPdf')}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary min-h-touch text-xs"
                    disabled={downloadingKey !== null}
                    onClick={() => void handleDownload(currentResume.id, 'docx', `tailored-resume-${currentResume.id}.docx`, 'modal-resume')}
                  >
                    {downloadingKey === 'modal-resume-docx' ? t('resume.reviewModal.downloading') : t('resume.reviewModal.downloadDocx')}
                  </button>
                </>
              )}
              {effectiveJobId && (
                <button
                  ref={uploadButtonRef}
                  type="button"
                  className="btn-soft min-h-touch text-xs"
                  onClick={() => setUploadOpen(true)}
                >
                  {t('resume.uploadOverride.openButton')}
                </button>
              )}
              {masterResume && onUseMaster && (
                <button
                  type="button"
                  className="btn-secondary min-h-touch text-xs"
                  onClick={onUseMaster}
                >
                  {t('resume.reviewModal.useMaster')}
                </button>
              )}
              {!currentResume.approved && typeof api.approveResume === 'function' && (
                <button
                  type="button"
                  className="btn-primary min-h-touch text-xs"
                  disabled={approveMut.isPending}
                  onClick={() => approveMut.mutate()}
                >
                  {approveMut.isPending ? t('resume.reviewModal.approving') : t('resume.reviewModal.approveVersion')}
                </button>
              )}
            </div>
          </div>

          <div
            className="mt-3 flex flex-wrap items-center justify-between gap-2 border-t pt-3"
            style={{ borderColor: 'var(--color-border)' }}
          >
            <div
              role="tablist"
              aria-label={t('resume.reviewModal.tabsAria')}
              className="flex flex-wrap gap-2"
            >
              <button
                id={diffTabId}
                type="button"
                role="tab"
                aria-selected={activeTab === 'diff'}
                aria-controls={diffPanelId}
                className={`min-h-touch rounded px-3 py-1.5 text-sm font-semibold border ${activeTab === 'diff' ? 'btn-primary' : 'btn-secondary'}`}
                onClick={() => setActiveTab('diff')}
              >
                {t('resume.reviewModal.tabDiff')}
              </button>
              <button
                id={coverTabId}
                type="button"
                role="tab"
                aria-selected={activeTab === 'cover'}
                aria-controls={coverPanelId}
                className={`min-h-touch rounded px-3 py-1.5 text-sm font-semibold border ${activeTab === 'cover' ? 'btn-primary' : 'btn-secondary'}`}
                onClick={() => setActiveTab('cover')}
              >
                {t('resume.reviewModal.tabCover')}
              </button>
            </div>

            <div
              role="group"
              aria-label={t('resume.preview.toggleAria')}
              className="inline-flex flex-wrap rounded-lg border border-border p-0.5"
              style={{ background: 'var(--color-surface-muted)' }}
            >
              <button
                type="button"
                aria-pressed={viewMode === 'diff'}
                className={`min-h-touch rounded-md px-2.5 py-1 text-xs font-semibold ${
                  viewMode === 'diff' ? 'btn-primary' : 'btn-ghost'
                }`}
                onClick={() => setViewMode('diff')}
              >
                {t('resume.preview.modeDiff')}
              </button>
              {activeTab === 'diff' && masterResume && (
                <button
                  type="button"
                  aria-pressed={viewMode === 'linediff'}
                  className={`min-h-touch rounded-md px-2.5 py-1 text-xs font-semibold ${
                    viewMode === 'linediff' ? 'btn-primary' : 'btn-ghost'
                  }`}
                  onClick={() => setViewMode('linediff')}
                >
                  {t('resume.preview.modeLineDiff')}
                </button>
              )}
              <button
                type="button"
                aria-pressed={viewMode === 'pdf'}
                disabled={activeTab === 'cover' && !currentCover}
                className={`min-h-touch rounded-md px-2.5 py-1 text-xs font-semibold ${
                  viewMode === 'pdf' ? 'btn-primary' : 'btn-ghost'
                }`}
                onClick={() => setViewMode('pdf')}
              >
                {t('resume.preview.modePdf')}
              </button>
            </div>
          </div>
        </header>

        <div className="flex-1 min-h-0 overflow-y-auto overflow-x-hidden px-4 py-4 sm:px-6 space-y-5">
          {actionMsg && (
            <p role="status" className="rounded border px-3 py-2 text-sm font-semibold" style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)', borderColor: 'var(--color-border)' }}>
              {actionMsg}
            </p>
          )}
          {actionErr && (
            <p role="alert" className="rounded border px-3 py-2 text-sm font-semibold" style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)', borderColor: 'var(--color-border)' }}>
              {actionErr}
            </p>
          )}

          {versionSection}

          {activeTab === 'diff' && (
            <div id={diffPanelId} role="tabpanel" aria-labelledby={diffTabId} className="space-y-4">
              {viewMode === 'pdf' ? (
                <DocumentPreviewPane documentId={currentResume.id} revision={pdfRevision} />
              ) : viewMode === 'linediff' && lineDiff ? (
                <section
                  data-testid="resume-line-diff"
                  aria-label={t('resume.preview.modeLineDiff')}
                  className="rounded border border-border p-4"
                  style={{ background: 'var(--color-surface)' }}
                >
                  <div className="mb-3 flex flex-wrap items-center gap-2 text-xs font-semibold tabular-nums">
                    <span
                      className="rounded px-2 py-0.5"
                      style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)' }}
                    >
                      +{lineDiffAdded} {t('resume.reviewModal.diffAdded')}
                    </span>
                    <span
                      className="rounded px-2 py-0.5"
                      style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}
                    >
                      -{lineDiffRemoved} {t('resume.reviewModal.diffRemoved')}
                    </span>
                  </div>
                  {lineDiffAdded === 0 && lineDiffRemoved === 0 ? (
                    <p className="text-sm text-muted">{t('resume.reviewModal.diffIdentical')}</p>
                  ) : (
                    <div className="max-h-96 overflow-y-auto font-mono text-xs leading-relaxed">
                      {lineDiff.map((line, idx) => (
                        <div
                          key={idx}
                          className="whitespace-pre-wrap break-words px-2 py-0.5"
                          style={
                            line.kind === 'add'
                              ? { background: 'var(--color-success-bg)', color: 'var(--color-success)' }
                              : line.kind === 'remove'
                                ? { background: 'var(--color-error-bg)', color: 'var(--color-error)' }
                                : { color: 'var(--color-muted)' }
                          }
                        >
                          {`${line.kind === 'add' ? '+ ' : line.kind === 'remove' ? '- ' : '  '}${line.text}`}
                        </div>
                      ))}
                    </div>
                  )}
                </section>
              ) : (
                <>
                  {typeof api.updateResume === 'function' && (
                    <div className="flex flex-wrap items-center justify-end gap-2">
                      {editingResume ? (
                        <>
                          <button
                            type="button"
                            className="btn-secondary min-h-touch text-xs"
                            disabled={saveResumeEditMut.isPending}
                            onClick={() => setEditingResume(false)}
                          >
                            {t('common.cancel')}
                          </button>
                          <button
                            type="button"
                            className="btn-primary min-h-touch text-xs"
                            disabled={saveResumeEditMut.isPending}
                            onClick={() => saveResumeEditMut.mutate()}
                          >
                            {saveResumeEditMut.isPending ? t('common.saving') : t('resume.reviewModal.saveEdits')}
                          </button>
                        </>
                      ) : (
                        <button
                          type="button"
                          className="btn-secondary min-h-touch text-xs"
                          onClick={beginEditResume}
                        >
                          {t('resume.reviewModal.editTailored')}
                        </button>
                      )}
                    </div>
                  )}

                  {editingResume ? (
                    <div className="space-y-4 rounded border border-border p-4" data-testid="inline-resume-editor">
                      <div>
                        <label htmlFor="edit-tailored-summary" className="block text-sm font-semibold text-ink">
                          {t('resume.summaryLabel')}
                        </label>
                        <textarea
                          id="edit-tailored-summary"
                          rows={4}
                          className="input mt-1"
                          value={editResumeSummary}
                          onChange={(e) => setEditResumeSummary(e.target.value)}
                        />
                      </div>
                      {(currentResume.content.experience ?? []).map((exp, idx) => (
                        <div key={idx} className="rounded border border-border p-3">
                          <label htmlFor={`edit-tailored-exp-${idx}`} className="block text-sm font-semibold text-ink">
                            {exp.role}{exp.company ? ` — ${exp.company}` : ''}
                          </label>
                          <textarea
                            id={`edit-tailored-exp-${idx}`}
                            rows={4}
                            className="input mt-1"
                            value={editResumeExpBullets[idx] ?? ''}
                            onChange={(e) =>
                              setEditResumeExpBullets((prev) =>
                                prev.map((v, i) => (i === idx ? e.target.value : v)),
                              )
                            }
                          />
                        </div>
                      ))}
                    </div>
                  ) : (
                  <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                    <div className="min-w-0">
                      {masterResume ? (
                        <ResumePreview content={masterResume.content} title={t('resume.reviewModal.masterTitle', { version: masterResume.version })} />
                      ) : (
                        <div className="rounded border p-4 text-sm text-muted" style={{ borderColor: 'var(--color-border)', background: 'var(--color-surface-muted)' }}>
                          {t('resume.reviewModal.masterUnavailable')}
                        </div>
                      )}
                    </div>
                    <div className="min-w-0">
                      <ResumePreview
                        content={currentResume.content}
                        title={job ? t('resume.reviewModal.tailoredTitleWithJob', { job: job.title }) : t('resume.reviewModal.tailoredTitle')}
                      />
                    </div>
                  </div>
                  )}

                  {(changeDiffs.length > 0 || gapDiffs.length > 0) && (
                    <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                      <section className="rounded border p-4" style={{ borderColor: 'var(--color-border)' }} aria-label={t('resume.reviewModal.diffSectionAria')}>
                        <h3 className="text-sm font-semibold text-ink">{t('resume.reviewModal.diffHeading')}</h3>
                        {changeDiffs.length === 0 ? (
                          <p className="mt-2 text-sm text-muted">{t('resume.reviewModal.diffEmpty')}</p>
                        ) : (
                          <ul className="mt-2 space-y-2 text-sm">
                            {changeDiffs.map((d, i) => (
                              <li key={i} className="break-words">
                                <strong>{formatDiffField(d.field, t)}:</strong>{' '}
                                {d.before ? (
                                  <>
                                    <span className="line-through text-muted">{d.before}</span> → {d.after}
                                  </>
                                ) : (
                                  d.after
                                )}
                              </li>
                            ))}
                          </ul>
                        )}
                      </section>

                      <section
                        className="rounded border p-4"
                        style={{
                          borderColor: 'var(--color-border)',
                          background: gapDiffs.length > 0 ? 'var(--color-warning-bg)' : 'var(--color-surface-muted)',
                        }}
                        aria-label={t('resume.reviewModal.gapsSectionAria')}
                      >
                        <h3 className="text-sm font-semibold text-ink">{t('resume.reviewModal.gapsHeading')}</h3>
                        {gapDiffs.length === 0 ? (
                          <p className="mt-2 text-sm text-muted">{t('resume.reviewModal.gapsEmpty')}</p>
                        ) : (
                          <ul className="mt-2 space-y-2 text-sm">
                            {gapDiffs.map((d, i) => (
                              <li key={i} className="break-words" style={{ color: 'var(--color-warning)' }}>
                                {d.after}
                              </li>
                            ))}
                          </ul>
                        )}
                      </section>
                    </div>
                  )}
                </>
              )}
            </div>
          )}

          {activeTab === 'cover' && (
            <div id={coverPanelId} role="tabpanel" aria-labelledby={coverTabId} className="space-y-4">
              {coverLettersQ.isPending && !currentCover ? (
                <p role="status" className="text-sm text-muted">{t('resume.reviewModal.loadingCover')}</p>
              ) : currentCover && viewMode === 'pdf' ? (
                <DocumentPreviewPane documentId={currentCover.id} revision={pdfRevision} />
              ) : currentCover ? (
                <section className="rounded border p-4 sm:p-5 space-y-4" style={{ borderColor: 'var(--color-border)' }}>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex flex-wrap items-center gap-2">
                      <h3 className="text-base font-semibold text-ink">{t('resume.reviewModal.tailoredCoverHeading')}</h3>
                      {currentCover.language && (
                        <span
                          className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold uppercase"
                          style={{ background: 'var(--color-surface-muted)', borderColor: 'var(--color-border)' }}
                        >
                          {currentCover.language.toUpperCase()}
                        </span>
                      )}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {typeof api.updateCoverLetter === 'function' && (
                        editingCover ? (
                          <>
                            <button
                              type="button"
                              className="btn-secondary min-h-touch text-xs"
                              disabled={saveCoverEditMut.isPending}
                              onClick={() => setEditingCover(false)}
                            >
                              {t('common.cancel')}
                            </button>
                            <button
                              type="button"
                              className="btn-primary min-h-touch text-xs"
                              disabled={saveCoverEditMut.isPending}
                              onClick={() => saveCoverEditMut.mutate()}
                            >
                              {saveCoverEditMut.isPending ? t('common.saving') : t('resume.reviewModal.saveEdits')}
                            </button>
                          </>
                        ) : (
                          <button
                            type="button"
                            className="btn-secondary min-h-touch text-xs"
                            onClick={beginEditCover}
                          >
                            {t('resume.reviewModal.editCover')}
                          </button>
                        )
                      )}
                      {typeof api.downloadDocument === 'function' && (
                        <>
                          <button
                            type="button"
                            className="btn-secondary min-h-touch text-xs"
                            disabled={downloadingKey !== null}
                            onClick={() => void handleDownload(currentCover.id, 'pdf', `cover-letter-${currentCover.id}.pdf`, 'modal-cover')}
                          >
                            {downloadingKey === 'modal-cover-pdf' ? t('resume.reviewModal.downloading') : t('resume.reviewModal.downloadPdf')}
                          </button>
                          <button
                            type="button"
                            className="btn-secondary min-h-touch text-xs"
                            disabled={downloadingKey !== null}
                            onClick={() => void handleDownload(currentCover.id, 'docx', `cover-letter-${currentCover.id}.docx`, 'modal-cover')}
                          >
                            {downloadingKey === 'modal-cover-docx' ? t('resume.reviewModal.downloading') : t('resume.reviewModal.downloadDocx')}
                          </button>
                        </>
                      )}
                      {effectiveJobId && typeof api.tailorCoverLetter === 'function' && (
                        <button
                          type="button"
                          className="btn-secondary min-h-touch text-xs"
                          disabled={generateCoverMut.isPending}
                          onClick={() => generateCoverMut.mutate()}
                        >
                          {generateCoverMut.isPending ? t('resume.reviewModal.generating') : t('resume.reviewModal.regenerateCover')}
                        </button>
                      )}
                    </div>
                  </div>

                  {editingCover ? (
                    <div className="space-y-3" data-testid="inline-cover-editor">
                      <div>
                        <label htmlFor="edit-cover-subject" className="block text-xs font-semibold text-ink">{t('followUpTemplates.subjectLabel')}</label>
                        <input id="edit-cover-subject" className="input mt-1" value={editCoverSubject} onChange={(e) => setEditCoverSubject(e.target.value)} />
                      </div>
                      <div>
                        <label htmlFor="edit-cover-greeting" className="block text-xs font-semibold text-ink">{t('resume.reviewModal.coverGreetingLabel')}</label>
                        <input id="edit-cover-greeting" className="input mt-1" value={editCoverGreeting} onChange={(e) => setEditCoverGreeting(e.target.value)} />
                      </div>
                      <div>
                        <label htmlFor="edit-cover-opening" className="block text-xs font-semibold text-ink">{t('resume.reviewModal.coverOpeningLabel')}</label>
                        <textarea id="edit-cover-opening" rows={2} className="input mt-1" value={editCoverOpening} onChange={(e) => setEditCoverOpening(e.target.value)} />
                      </div>
                      <div>
                        <label htmlFor="edit-cover-body" className="block text-xs font-semibold text-ink">{t('followUpTemplates.bodyLabel')}</label>
                        <textarea id="edit-cover-body" rows={6} className="input mt-1" value={editCoverBody} onChange={(e) => setEditCoverBody(e.target.value)} />
                      </div>
                      <div className="grid gap-3 sm:grid-cols-2">
                        <div>
                          <label htmlFor="edit-cover-closing" className="block text-xs font-semibold text-ink">{t('resume.reviewModal.coverClosingLabel')}</label>
                          <input id="edit-cover-closing" className="input mt-1" value={editCoverClosing} onChange={(e) => setEditCoverClosing(e.target.value)} />
                        </div>
                        <div>
                          <label htmlFor="edit-cover-signature" className="block text-xs font-semibold text-ink">{t('resume.reviewModal.coverSignatureLabel')}</label>
                          <input id="edit-cover-signature" className="input mt-1" value={editCoverSignature} onChange={(e) => setEditCoverSignature(e.target.value)} />
                        </div>
                      </div>
                    </div>
                  ) : (
                  <div className="space-y-3 text-sm leading-relaxed text-body">
                    {typeof coverContent.subject === 'string' && coverContent.subject.trim() && (
                      <p className="font-semibold text-ink">{coverContent.subject}</p>
                    )}
                    {typeof coverContent.greeting === 'string' && coverContent.greeting.trim() && (
                      <p>{coverContent.greeting}</p>
                    )}
                    {typeof coverContent.opening === 'string' && coverContent.opening.trim() && (
                      <p>{coverContent.opening}</p>
                    )}
                    {coverParagraphs.map((para, idx) => (
                      <p key={idx}>{para}</p>
                    ))}
                    {typeof coverContent.closing === 'string' && coverContent.closing.trim() && (
                      <p>{coverContent.closing}</p>
                    )}
                    {typeof coverContent.signature === 'string' && coverContent.signature.trim() && (
                      <p className="font-medium text-ink">{coverContent.signature}</p>
                    )}
                  </div>
                  )}
                </section>
              ) : (
                <section className="rounded border p-4 sm:p-5" style={{ borderColor: 'var(--color-border)', background: 'var(--color-surface-muted)' }}>
                  <h3 className="text-base font-semibold text-ink">{t('resume.reviewModal.noCoverHeading')}</h3>
                  <p className="mt-1 text-sm text-muted">
                    {t('resume.reviewModal.noCoverBody')}
                  </p>
                  {effectiveJobId && typeof api.tailorCoverLetter === 'function' && (
                    <button
                      type="button"
                      className="btn-primary mt-3 min-h-touch"
                      disabled={generateCoverMut.isPending}
                      onClick={() => generateCoverMut.mutate()}
                    >
                      {generateCoverMut.isPending ? t('resume.reviewModal.generating') : t('resume.reviewModal.generateCover')}
                    </button>
                  )}
                </section>
              )}
            </div>
          )}

          <section className="rounded border p-4 space-y-3" style={{ borderColor: 'var(--color-border)' }} aria-label={t('resume.reviewModal.provenanceAria')}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-base font-semibold text-ink">{t('resume.reviewModal.provenanceHeading')}</h3>
              <div className="flex flex-wrap items-center gap-2">
                {grounding ? (
                  <span
                    className="inline-flex items-center rounded border px-2.5 py-0.5 text-xs font-semibold"
                    style={{
                      background: grounding.grounded ? 'var(--color-success-bg)' : 'var(--color-warning-bg)',
                      color: grounding.grounded ? 'var(--color-success)' : 'var(--color-warning)',
                      borderColor: 'var(--color-border)',
                    }}
                  >
                    {grounding.grounded ? t('resume.reviewModal.groundedOk') : t('resume.reviewModal.groundedFlagged')}
                  </span>
                ) : (
                  <span className="text-xs text-muted">{t('resume.reviewModal.provenancePending')}</span>
                )}
                {quality && (
                  <span
                    className="inline-flex items-center rounded border px-2.5 py-0.5 text-xs font-semibold"
                    style={{
                      background: quality.publishable ? 'var(--color-success-bg)' : 'var(--color-warning-bg)',
                      color: quality.publishable ? 'var(--color-success)' : 'var(--color-warning)',
                      borderColor: 'var(--color-border)',
                    }}
                  >
                    {quality.publishable ? t('resume.reviewModal.publishable') : t('resume.reviewModal.reviewWarnings')}
                  </span>
                )}
              </div>
            </div>

            {typeof grounding?.summary === 'string' && grounding.summary.trim() ? (
              <p className="text-sm text-body">{grounding.summary}</p>
            ) : null}
            {groundingClaims.length > 0 && (
              <ul className="space-y-1 text-sm" style={{ color: 'var(--color-warning)' }}>
                {groundingClaims.map((claim, idx) => (
                  <li key={idx}>
                    {claim.section ? <strong>{claim.section}: </strong> : null}
                    {claim.text}
                    {claim.reason ? ` (${claim.reason})` : ''}
                  </li>
                ))}
              </ul>
            )}

            {quality && (
              <div className="border-t pt-3 text-sm space-y-1.5" style={{ borderColor: 'var(--color-border)' }}>
                <div className="flex flex-wrap items-center gap-3">
                  <span>
                    <strong>{t('resume.reviewModal.publishableLabel')}</strong>{' '}
                    <span style={{ color: quality.publishable ? 'var(--color-success)' : 'var(--color-warning)' }}>
                      {quality.publishable ? t('resume.reviewModal.yes') : t('resume.reviewModal.needsReview')}
                    </span>
                  </span>
                  <span className="text-muted">
                    {typeof quality.evidence_coverage_percent === 'number'
                      ? t('resume.reviewModal.evidenceCoverage', { pct: Math.round(quality.evidence_coverage_percent) })
                      : t('resume.reviewModal.evidenceNotScored')}
                  </span>
                </div>
                {hardIssues.length > 0 && (
                  <p style={{ color: 'var(--color-error)' }}>
                    {t('resume.reviewModal.hardChecks')} {hardIssues.map((i) => (typeof i === 'object' && i && 'message' in i ? String((i as Record<string, unknown>).message) : String(i))).join('; ')}
                  </p>
                )}
                {softIssues.length > 0 && (
                  <p className="text-muted">
                    {t('resume.reviewModal.notes')} {softIssues.map((i) => (typeof i === 'object' && i && 'message' in i ? String((i as Record<string, unknown>).message) : String(i))).join('; ')}
                  </p>
                )}
              </div>
            )}
          </section>

          <section className="rounded border p-4 space-y-3" style={{ borderColor: 'var(--color-border)' }} aria-label={t('resume.reviewModal.recruiterAria')}>
            <div className="flex flex-wrap items-center justify-between gap-2">
              <h3 className="text-base font-semibold text-ink">{t('resume.reviewModal.recruiterHeading')}</h3>
              <div className="flex flex-wrap items-center gap-2">
                {recruiterReview && (
                  <>
                    <span
                      className="inline-flex items-center rounded border px-2.5 py-0.5 text-xs font-semibold tabular-nums"
                      style={{ background: 'var(--color-surface-muted)', color: 'var(--color-ink)', borderColor: 'var(--color-border)' }}
                    >
                      {t('resume.reviewModal.trustScore', { score: Math.round(recruiterReview.trustScore) })}
                    </span>
                    <span
                      className="inline-flex items-center rounded border px-2.5 py-0.5 text-xs font-semibold uppercase"
                      style={{
                        background: verdictStyle(recruiterReview.verdict).bg,
                        color: verdictStyle(recruiterReview.verdict).fg,
                        borderColor: 'var(--color-border)',
                      }}
                    >
                      {recruiterReview.verdict}
                    </span>
                  </>
                )}
              </div>
            </div>

            {recruiterReview ? (
              <div className="space-y-3 text-sm">
                {recruiterReview.summary && <p className="text-body">{recruiterReview.summary}</p>}
                {Array.isArray(recruiterReview.whyMe) && recruiterReview.whyMe.length > 0 && (
                  <div>
                    <h4 className="font-semibold text-ink">{t('resume.reviewModal.whyMeHeading')}</h4>
                    <ul className="mt-1 list-disc ps-5 space-y-1">
                      {recruiterReview.whyMe.slice(0, 5).map((item, idx) => (
                        <li key={idx}>{item}</li>
                      ))}
                    </ul>
                  </div>
                )}
                {Array.isArray(recruiterReview.concerns) && recruiterReview.concerns.length > 0 && (
                  <div>
                    <h4 className="font-semibold text-ink">{t('resume.reviewModal.concernsHeading')}</h4>
                    <ul className="mt-2 space-y-2">
                      {recruiterReview.concerns.map((c, idx) => (
                        <li key={idx} className="rounded border p-2.5" style={{ borderColor: 'var(--color-border)', background: 'var(--color-surface-muted)' }}>
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-semibold text-ink">{c.area}</span>
                            <span
                              className="rounded px-2 py-0.5 text-xs font-semibold uppercase"
                              style={{
                                background: c.severity === 'high' ? 'var(--color-error-bg)' : 'var(--color-warning-bg)',
                                color: c.severity === 'high' ? 'var(--color-error)' : 'var(--color-warning)',
                              }}
                            >
                              {c.severity}
                            </span>
                          </div>
                          <p className="mt-1 text-body">{c.detail}</p>
                          <p className="mt-1 text-xs text-muted"><strong>{t('resume.reviewModal.defenseLabel')}</strong> {c.defenseStrategy}</p>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            ) : (
              <p className="text-sm text-muted">
                {t('resume.reviewModal.recruiterEmpty')}
              </p>
            )}

            <div className="flex flex-wrap items-center gap-2 pt-1">
              {typeof api.runRecruiterReview === 'function' && (
                <button
                  type="button"
                  className="btn-secondary min-h-touch text-xs"
                  disabled={recruiterMut.isPending}
                  onClick={() => recruiterMut.mutate()}
                >
                  {recruiterMut.isPending ? t('resume.reviewModal.runningRecruiter') : t('resume.reviewModal.runRecruiter')}
                </button>
              )}
              <Link
                to="/interview"
                className="btn-secondary inline-flex items-center min-h-touch text-xs"
                onClick={onClose}
              >
                {t('resume.reviewModal.practiceInterview')}
              </Link>
            </div>
          </section>
        </div>
      </div>
    </div>
  );

  const handleCustomUploaded = (doc: CustomJobDocumentOut) => {
    setActionErr('');
    setActionMsg(t('resume.uploadOverride.uploadedToast'));
    if (doc.kind === 'resume' && doc.id) {
      const merged: TailoredResume = {
        ...currentResume,
        id: doc.id,
        ...(doc.content && Object.keys(doc.content).length > 0 ? { content: doc.content as ResumeContent } : {}),
      };
      setResumeOverride({ sourceId: tailoredResume.id, resume: merged });
      setPdfRevision((r) => r + 1);
      onTailoredResumeUpdated?.(merged);
    } else if (doc.kind === 'cover_letter' && doc.id) {
      const uploadedCover: CoverLetter = {
        id: doc.id,
        userId: currentCover?.userId ?? currentResume.userId,
        profileId: profileId ?? currentResume.profileId ?? null,
        kind: 'tailored',
        version: (currentCover?.version ?? 0) + 1,
        approved: false,
        jobId: effectiveJobId || null,
        content: (doc.content && Object.keys(doc.content).length > 0 ? doc.content : {}) as CoverLetterContent,
      };
      setCoverOverride({ jobId: effectiveJobId, letter: uploadedCover });
      setPdfRevision((r) => r + 1);
      onCoverLetterUpdated?.(uploadedCover);
    }
    void qc.invalidateQueries({ queryKey: ['cover-letters'] });
    void qc.invalidateQueries({ queryKey: ['resumes'] });
    void qc.invalidateQueries({ queryKey: ['master-resume'] });
  };

  const renderedModal = (
    <>
      {modalContent}
      {effectiveJobId && (
        <UploadDocsDialog
          open={uploadOpen}
          jobId={effectiveJobId}
          jobLabel={jobHeading}
          returnFocusRef={uploadButtonRef}
          onClose={() => setUploadOpen(false)}
          onUploaded={handleCustomUploaded}
        />
      )}
    </>
  );

  return typeof document !== 'undefined' ? createPortal(renderedModal, document.body) : renderedModal;
}
