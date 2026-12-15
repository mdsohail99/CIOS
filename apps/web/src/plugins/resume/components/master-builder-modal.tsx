import { useEffect, useId, useRef, useState, type RefObject } from 'react';
import { createPortal } from 'react-dom';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import type {
  GenerateMasterCoverOut,
  GenerateMasterResumeOut,
} from '../../../lib/types';
import { ResumePreview } from './resume-preview';

export interface MasterBuilderModalProps {
  open: boolean;
  onClose: () => void;
  returnFocusRef?: RefObject<HTMLElement | null>;
  profileId?: string;
  onSaved?: (kind: 'resume' | 'cover') => void;
}

type BuilderTab = 'resume' | 'cover';

export function MasterBuilderModal({
  open,
  onClose,
  returnFocusRef,
  profileId,
  onSaved,
}: MasterBuilderModalProps) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const titleId = useId();
  const resumeTabId = useId();
  const coverTabId = useId();
  const resumePanelId = useId();
  const coverPanelId = useId();
  const notesId = useId();
  const targetRoleId = useId();
  const companyId = useId();
  const toneId = useId();
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const previousActiveRef = useRef<HTMLElement | null>(null);

  const [activeTab, setActiveTab] = useState<BuilderTab>('resume');
  const [notes, setNotes] = useState('');
  const [targetRole, setTargetRole] = useState('');
  const [company, setCompany] = useState('');
  const [tone, setTone] = useState('');
  const [errorMsg, setErrorMsg] = useState('');
  const [statusMsg, setStatusMsg] = useState('');
  const [resumeDraft, setResumeDraft] = useState<GenerateMasterResumeOut | null>(null);
  const [coverDraft, setCoverDraft] = useState<GenerateMasterCoverOut | null>(null);
  const [resumeSaved, setResumeSaved] = useState(false);
  const [coverSaved, setCoverSaved] = useState(false);
  const [coverCopied, setCoverCopied] = useState(false);

  const returnFocusRefLatest = useRef(returnFocusRef);

  useEffect(() => {
    returnFocusRefLatest.current = returnFocusRef;
  }, [returnFocusRef]);

  const handleClose = () => {
    onClose();
  };

  const generateResumeMut = useMutation({
    mutationFn: () =>
      api.generateMasterResume({
        notes: notes.trim(),
        ...(targetRole.trim() ? { targetRole: targetRole.trim() } : {}),
        ...(profileId ? { profileId } : {}),
        saveAsDraft: false,
      }),
    onMutate: () => {
      setErrorMsg('');
      setStatusMsg('');
      setResumeSaved(false);
    },
    onSuccess: (res) => {
      setResumeDraft(res);
      if (res.resumeId) {
        setResumeSaved(true);
        setStatusMsg(t('resume.masterBuilder.savedToast'));
        void qc.invalidateQueries({ queryKey: ['master-resume'] });
        void qc.invalidateQueries({ queryKey: ['profiles'] });
        onSaved?.('resume');
      }
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('resume.masterBuilder.generateError'));
    },
  });

  const generateCoverMut = useMutation({
    mutationFn: () =>
      api.generateMasterCoverLetter({
        notes: notes.trim(),
        ...(targetRole.trim() ? { targetRole: targetRole.trim() } : {}),
        ...(company.trim() ? { company: company.trim() } : {}),
        ...(tone.trim() ? { tone: tone.trim() } : {}),
        ...(profileId ? { profileId } : {}),
      }),
    onMutate: () => {
      setErrorMsg('');
      setStatusMsg('');
      setCoverSaved(false);
      setCoverCopied(false);
    },
    onSuccess: (res) => {
      setCoverDraft(res);
      setStatusMsg(t('resume.masterBuilder.coverReadyToast'));
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('resume.masterBuilder.generateError'));
    },
  });

  const saveCoverMut = useMutation({
    mutationFn: () => {
      if (!coverDraft) throw new Error('No cover letter draft to save');
      const paragraphs = coverDraft.content.split(/\n\s*\n/).map((p) => p.trim()).filter(Boolean);
      return api.saveMasterCoverLetter(
        { body: coverDraft.content, paragraphs, text: coverDraft.content },
        profileId,
      );
    },
    onMutate: () => {
      setErrorMsg('');
      setStatusMsg('');
    },
    onSuccess: () => {
      setCoverSaved(true);
      setStatusMsg(t('resume.masterBuilder.coverSavedToast'));
      void qc.invalidateQueries({ queryKey: ['master-cover-letter'] });
      void qc.invalidateQueries({ queryKey: ['cover-letters'] });
      onSaved?.('cover');
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('resume.masterBuilder.saveError'));
    },
  });

  const saveMasterMut = useMutation({
    mutationFn: () => {
      if (!resumeDraft) throw new Error('No draft to save');
      return api.updateMasterResume(
        resumeDraft.content as Record<string, unknown>,
        profileId ? { profileId } : undefined,
      );
    },
    onMutate: () => {
      setErrorMsg('');
      setStatusMsg('');
    },
    onSuccess: () => {
      setResumeSaved(true);
      setStatusMsg(t('resume.masterBuilder.savedToast'));
      void qc.invalidateQueries({ queryKey: ['master-resume'] });
      void qc.invalidateQueries({ queryKey: ['profiles'] });
      onSaved?.('resume');
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('resume.masterBuilder.saveError'));
    },
  });

  const isBusy = generateResumeMut.isPending || generateCoverMut.isPending || saveMasterMut.isPending || saveCoverMut.isPending;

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
      if (e.key === 'Escape' && !isBusy) {
        e.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose, isBusy]);

  if (!open) return null;

  const hasMasterResume = resumeSaved || Boolean(qc.getQueryData(['master-resume', profileId ?? 'active']));

  const handleGenerate = () => {
    setErrorMsg('');
    setStatusMsg('');
    if (!notes.trim() && !(activeTab === 'cover' && hasMasterResume)) {
      setErrorMsg(t('resume.masterBuilder.notesRequiredError'));
      return;
    }
    if (activeTab === 'resume') {
      generateResumeMut.mutate();
    } else {
      generateCoverMut.mutate();
    }
  };

  const modal = (
    <div
      className="fixed inset-0 z-[85] flex items-center justify-center p-3 sm:p-6 overflow-hidden"
      style={{ background: 'var(--color-overlay)' }}
      role="presentation"
      onClick={(e) => {
        if (e.target === e.currentTarget && !isBusy) handleClose();
      }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        data-testid="master-builder-modal"
        className="flex w-full max-w-4xl max-h-[90dvh] flex-col overflow-hidden rounded-lg border shadow-xl"
        style={{
          background: 'var(--color-surface)',
          borderColor: 'var(--color-border)',
          color: 'var(--color-body)',
        }}
      >
        <header
          className="shrink-0 border-b px-4 py-3 sm:px-6"
          style={{ borderColor: 'var(--color-border)' }}
        >
          <div className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <h2 id={titleId} className="text-lg font-bold text-ink">
                {t('resume.masterBuilder.title')}
              </h2>
              <p className="mt-0.5 text-sm text-muted">
                {t('resume.masterBuilder.subtitle')}
              </p>
            </div>
            <button
              ref={closeButtonRef}
              type="button"
              className="btn-secondary min-h-touch min-w-[44px] shrink-0 text-xs"
              disabled={isBusy}
              onClick={handleClose}
              aria-label={t('resume.masterBuilder.closeAria')}
            >
              {t('resume.masterBuilder.close')}
            </button>
          </div>

          <div
            role="tablist"
            aria-label={t('resume.masterBuilder.tabsAria')}
            className="mt-3 flex flex-wrap gap-2 border-t pt-3"
            style={{ borderColor: 'var(--color-border)' }}
          >
            <button
              id={resumeTabId}
              type="button"
              role="tab"
              aria-selected={activeTab === 'resume'}
              aria-controls={resumePanelId}
              className={`min-h-touch rounded px-3 py-1.5 text-sm font-semibold border ${
                activeTab === 'resume' ? 'btn-primary' : 'btn-secondary'
              }`}
              onClick={() => {
                setActiveTab('resume');
                setErrorMsg('');
                setStatusMsg('');
              }}
            >
              {t('resume.masterBuilder.tabResume')}
            </button>
            <button
              id={coverTabId}
              type="button"
              role="tab"
              aria-selected={activeTab === 'cover'}
              aria-controls={coverPanelId}
              className={`min-h-touch rounded px-3 py-1.5 text-sm font-semibold border ${
                activeTab === 'cover' ? 'btn-primary' : 'btn-secondary'
              }`}
              onClick={() => {
                setActiveTab('cover');
                setErrorMsg('');
                setStatusMsg('');
              }}
            >
              {t('resume.masterBuilder.tabCover')}
            </button>
          </div>
        </header>

        <div className="flex-1 min-h-0 overflow-y-auto px-4 py-4 sm:px-6 space-y-4">
          {statusMsg && (
            <p
              role="status"
              className="rounded border px-3 py-2 text-sm font-semibold"
              style={{
                background: 'var(--color-success-bg)',
                color: 'var(--color-success)',
                borderColor: 'var(--color-border)',
              }}
            >
              {statusMsg}
            </p>
          )}
          {errorMsg && (
            <p
              role="alert"
              className="rounded border px-3 py-2 text-sm font-semibold"
              style={{
                background: 'var(--color-error-bg)',
                color: 'var(--color-error)',
                borderColor: 'var(--color-border)',
              }}
            >
              {errorMsg}
            </p>
          )}

          <div
            id={activeTab === 'resume' ? resumePanelId : coverPanelId}
            role="tabpanel"
            aria-labelledby={activeTab === 'resume' ? resumeTabId : coverTabId}
            className="space-y-4"
          >
            <div>
              <label htmlFor={targetRoleId} className="block text-sm font-semibold text-ink">
                {t('resume.masterBuilder.targetRoleLabel')}
              </label>
              <input
                id={targetRoleId}
                type="text"
                className="input mt-1"
                value={targetRole}
                disabled={isBusy}
                onChange={(e) => setTargetRole(e.target.value)}
                placeholder={t('resume.masterBuilder.targetRolePlaceholder')}
              />
            </div>

            {activeTab === 'cover' && (
              <div className="grid gap-4 sm:grid-cols-2">
                <div>
                  <label htmlFor={companyId} className="block text-sm font-semibold text-ink">
                    {t('resume.masterBuilder.companyLabel')}
                  </label>
                  <input
                    id={companyId}
                    type="text"
                    className="input mt-1"
                    value={company}
                    disabled={isBusy}
                    onChange={(e) => setCompany(e.target.value)}
                    placeholder={t('resume.masterBuilder.companyPlaceholder')}
                  />
                </div>
                <div>
                  <label htmlFor={toneId} className="block text-sm font-semibold text-ink">
                    {t('resume.masterBuilder.toneLabel')}
                  </label>
                  <input
                    id={toneId}
                    type="text"
                    className="input mt-1"
                    value={tone}
                    disabled={isBusy}
                    onChange={(e) => setTone(e.target.value)}
                    placeholder={t('resume.masterBuilder.tonePlaceholder')}
                  />
                </div>
              </div>
            )}

            <div>
              <label htmlFor={notesId} className="block text-sm font-semibold text-ink">
                {t('resume.masterBuilder.notesLabel')}
              </label>
              <textarea
                id={notesId}
                className="input mt-1"
                rows={6}
                value={notes}
                disabled={isBusy}
                onChange={(e) => setNotes(e.target.value)}
                placeholder={t('resume.masterBuilder.notesPlaceholder')}
              />
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn-primary min-h-touch text-xs"
                disabled={isBusy}
                onClick={handleGenerate}
              >
                {generateResumeMut.isPending || generateCoverMut.isPending
                  ? t('resume.masterBuilder.generating')
                  : t('resume.masterBuilder.generateButton')}
              </button>
            </div>

            {activeTab === 'resume' && resumeDraft && (
              <section className="space-y-3 border-t pt-4" style={{ borderColor: 'var(--color-border)' }}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-base font-semibold text-ink">
                      {t('resume.masterBuilder.previewHeading')}
                    </h3>
                    <span
                      className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold"
                      style={{
                        background: 'var(--color-surface-muted)',
                        color: 'var(--color-ink)',
                        borderColor: 'var(--color-border)',
                      }}
                    >
                      {resumeDraft.usedLlm
                        ? t('resume.masterBuilder.modeLlm')
                        : t('resume.masterBuilder.modeDeterministic')}
                    </span>
                    {resumeSaved && (
                      <span
                        className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold"
                        style={{
                          background: 'var(--color-success-bg)',
                          color: 'var(--color-success)',
                          borderColor: 'var(--color-border)',
                        }}
                      >
                        {t('resume.masterBuilder.savedBadge')}
                      </span>
                    )}
                  </div>

                  <div className="flex flex-wrap items-center gap-2">
                    {!resumeSaved && typeof api.updateMasterResume === 'function' && (
                      <button
                        type="button"
                        className="btn-primary min-h-touch text-xs"
                        disabled={saveMasterMut.isPending}
                        onClick={() => saveMasterMut.mutate()}
                      >
                        {saveMasterMut.isPending
                          ? t('resume.masterBuilder.saving')
                          : t('resume.masterBuilder.saveMasterButton')}
                      </button>
                    )}
                    {resumeSaved && (
                      <button
                        type="button"
                        className="btn-secondary min-h-touch text-xs"
                        onClick={handleClose}
                      >
                        {t('resume.masterBuilder.done')}
                      </button>
                    )}
                  </div>
                </div>

                {Array.isArray(resumeDraft.notes) && resumeDraft.notes.length > 0 && (
                  <ul className="space-y-1 text-xs text-muted">
                    {resumeDraft.notes.map((note, idx) => (
                      <li key={idx}>{note}</li>
                    ))}
                  </ul>
                )}

                <ResumePreview content={resumeDraft.content} />
              </section>
            )}

            {activeTab === 'cover' && coverDraft && (
              <section className="space-y-3 border-t pt-4" style={{ borderColor: 'var(--color-border)' }}>
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-base font-semibold text-ink">
                      {t('resume.masterBuilder.previewHeading')}
                    </h3>
                    <span
                      className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold"
                      style={{
                        background: 'var(--color-surface-muted)',
                        color: 'var(--color-ink)',
                        borderColor: 'var(--color-border)',
                      }}
                    >
                      {coverDraft.usedLlm
                        ? t('resume.masterBuilder.modeLlm')
                        : t('resume.masterBuilder.modeDeterministic')}
                    </span>
                    {coverSaved && (
                      <span
                        className="inline-flex items-center rounded border px-2 py-0.5 text-xs font-semibold"
                        style={{
                          background: 'var(--color-success-bg)',
                          color: 'var(--color-success)',
                          borderColor: 'var(--color-border)',
                        }}
                      >
                        {t('resume.masterBuilder.savedBadge')}
                      </span>
                    )}
                  </div>
                  <div className="flex flex-wrap items-center gap-2">
                    <button
                      type="button"
                      className="btn-secondary min-h-touch text-xs"
                      onClick={async () => {
                        try {
                          await navigator.clipboard.writeText(coverDraft.content);
                          setCoverCopied(true);
                          window.setTimeout(() => setCoverCopied(false), 1800);
                        } catch { /* ignore */ }
                      }}
                    >
                      {coverCopied ? t('agent.copied') : t('resume.masterBuilder.copyCoverButton')}
                    </button>
                    <button
                      type="button"
                      className="btn-secondary min-h-touch text-xs"
                      onClick={() => {
                        const blob = new Blob([coverDraft.content], { type: 'text/plain;charset=utf-8' });
                        const url = URL.createObjectURL(blob);
                        const a = document.createElement('a');
                        a.href = url;
                        a.download = 'master-cover-letter.txt';
                        document.body.appendChild(a);
                        a.click();
                        a.remove();
                        URL.revokeObjectURL(url);
                      }}
                    >
                      {t('resume.masterBuilder.downloadCoverButton')}
                    </button>
                    {!coverSaved && typeof api.saveMasterCoverLetter === 'function' && (
                      <button
                        type="button"
                        className="btn-primary min-h-touch text-xs"
                        disabled={saveCoverMut.isPending}
                        onClick={() => saveCoverMut.mutate()}
                      >
                        {saveCoverMut.isPending
                          ? t('resume.masterBuilder.saving')
                          : t('resume.masterBuilder.saveCoverButton')}
                      </button>
                    )}
                  </div>
                </div>

                <div
                  className="whitespace-pre-wrap rounded border p-4 text-sm leading-relaxed text-body"
                  style={{ borderColor: 'var(--color-border)' }}
                >
                  {coverDraft.content}
                </div>
              </section>
            )}
          </div>
        </div>
      </div>
    </div>
  );

  return typeof document !== 'undefined' ? createPortal(modal, document.body) : modal;
}
