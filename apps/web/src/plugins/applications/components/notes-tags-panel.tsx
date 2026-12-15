import { useId, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { formatDate } from '@cios/design-system';
import { api, ApiError } from '../../../lib/api';
import type { ApplicationNote } from '../../../lib/types';

export interface NotesTagsPanelProps {
  applicationId: string;
  initialNotes?: ApplicationNote[];
  initialTags?: string[];
}

function makeNoteId(): string {
  return typeof crypto !== 'undefined' && 'randomUUID' in crypto
    ? crypto.randomUUID()
    : `note-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export function NotesTagsPanel({
  applicationId,
  initialNotes = [],
  initialTags = [],
}: NotesTagsPanelProps) {
  const { t } = useTranslation();
  const qc = useQueryClient();

  const headingId = useId();
  const tagInputId = useId();
  const noteInputId = useId();

  const [override, setOverride] = useState<{
    appId: string;
    tags?: string[];
    notes?: ApplicationNote[];
  } | null>(null);
  const [tagDraft, setTagDraft] = useState('');
  const [noteDraft, setNoteDraft] = useState('');
  const [statusMsg, setStatusMsg] = useState('');
  const [errorMsg, setErrorMsg] = useState('');

  const tags =
    override?.appId === applicationId && override.tags !== undefined ? override.tags : initialTags;
  const notes =
    override?.appId === applicationId && override.notes !== undefined
      ? override.notes
      : initialNotes;

  const saveMetaMut = useMutation({
    mutationFn: (body: { notes?: ApplicationNote[]; tags?: string[] }) =>
      api.updateApplicationMeta(applicationId, body),
    onMutate: () => {
      setStatusMsg('');
      setErrorMsg('');
    },
    onSuccess: (updated, vars) => {
      setOverride((prev) => ({
        appId: applicationId,
        tags:
          vars.tags !== undefined
            ? (updated?.tags ?? vars.tags)
            : prev?.appId === applicationId
              ? prev.tags
              : undefined,
        notes:
          vars.notes !== undefined
            ? (updated?.notes ?? vars.notes)
            : prev?.appId === applicationId
              ? prev.notes
              : undefined,
      }));
      setStatusMsg(t('notesTags.saved'));
      void qc.invalidateQueries({ queryKey: ['application', applicationId] });
      void qc.invalidateQueries({ queryKey: ['applications'] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('notesTags.saveFailed'));
    },
  });

  function handleAddTag(e?: React.FormEvent) {
    e?.preventDefault();
    const cleaned = tagDraft.trim();
    if (!cleaned || typeof api.updateApplicationMeta !== 'function') return;
    if (tags.some((existing) => existing.toLowerCase() === cleaned.toLowerCase())) {
      setTagDraft('');
      return;
    }
    const nextTags = [...tags, cleaned];
    setTagDraft('');
    saveMetaMut.mutate({ tags: nextTags });
  }

  function handleRemoveTag(tagToRemove: string) {
    if (typeof api.updateApplicationMeta !== 'function') return;
    const nextTags = tags.filter((tag) => tag !== tagToRemove);
    saveMetaMut.mutate({ tags: nextTags });
  }

  function handleAddNote(e: React.FormEvent) {
    e.preventDefault();
    const cleaned = noteDraft.trim();
    if (!cleaned || typeof api.updateApplicationMeta !== 'function') return;
    const newNote: ApplicationNote = {
      id: makeNoteId(),
      text: cleaned,
      createdAt: new Date().toISOString(),
    };
    const nextNotes = [...notes, newNote];
    setNoteDraft('');
    saveMetaMut.mutate({ notes: nextNotes });
  }

  function handleDeleteNote(noteId: string) {
    if (typeof api.updateApplicationMeta !== 'function') return;
    const nextNotes = notes.filter((n) => n.id !== noteId);
    saveMetaMut.mutate({ notes: nextNotes });
  }

  return (
    <section className="card mt-6 p-5" aria-labelledby={headingId} data-testid="notes-tags-panel">
      <h2 id={headingId} className="text-lg font-semibold text-ink">
        {t('notesTags.heading')}
      </h2>

      {statusMsg && (
        <p role="status" className="mt-2 text-sm font-semibold" style={{ color: 'var(--color-success)' }}>
          {statusMsg}
        </p>
      )}
      {errorMsg && (
        <p
          role="alert"
          className="mt-2 rounded border px-3 py-2 text-sm font-semibold break-words"
          style={{
            background: 'var(--color-error-bg)',
            color: 'var(--color-error)',
            borderColor: 'var(--color-border)',
          }}
        >
          {errorMsg}
        </p>
      )}

      {/* Tags */}
      <div className="mt-4">
        <h3 className="text-sm font-semibold text-ink">{t('notesTags.tagsHeading')}</h3>
        {tags.length === 0 ? (
          <p className="mt-1.5 text-sm text-muted">{t('notesTags.noTags')}</p>
        ) : (
          <ul className="mt-2 flex flex-wrap gap-2" aria-label={t('notesTags.tagsAria')}>
            {tags.map((tag) => (
              <li
                key={tag}
                className="inline-flex items-center gap-1.5 rounded-full border border-border px-2.5 py-1 text-xs font-semibold text-ink"
                style={{ background: 'var(--color-surface-muted)' }}
              >
                <span>{tag}</span>
                <button
                  type="button"
                  className="inline-flex h-4 w-4 items-center justify-center rounded-full text-muted hover:text-ink"
                  aria-label={t('notesTags.removeTagAria', { tag })}
                  disabled={saveMetaMut.isPending}
                  onClick={() => handleRemoveTag(tag)}
                >
                  ×
                </button>
              </li>
            ))}
          </ul>
        )}
        <form onSubmit={handleAddTag} className="mt-3 flex flex-wrap items-end gap-2">
          <div className="min-w-0 flex-1 sm:max-w-xs">
            <label htmlFor={tagInputId} className="sr-only">
              {t('notesTags.tagInputLabel')}
            </label>
            <input
              id={tagInputId}
              type="text"
              className="input min-h-touch w-full"
              value={tagDraft}
              onChange={(e) => setTagDraft(e.target.value)}
              placeholder={t('notesTags.tagPlaceholder')}
              disabled={saveMetaMut.isPending}
            />
          </div>
          <button
            type="submit"
            className="btn-secondary min-h-touch"
            disabled={saveMetaMut.isPending || !tagDraft.trim()}
          >
            {t('notesTags.addTagButton')}
          </button>
        </form>
      </div>

      {/* Notes */}
      <div className="mt-6 border-t border-border pt-4">
        <h3 className="text-sm font-semibold text-ink">{t('notesTags.notesHeading')}</h3>
        {notes.length === 0 ? (
          <p className="mt-1.5 text-sm text-muted">{t('notesTags.noNotes')}</p>
        ) : (
          <ul className="mt-2 space-y-2.5" aria-label={t('notesTags.notesAria')}>
            {notes.map((note) => (
              <li
                key={note.id}
                data-note-id={note.id}
                className="flex flex-col gap-2 rounded-lg border border-border p-3 sm:flex-row sm:items-start sm:justify-between"
              >
                <div className="min-w-0 flex-1">
                  <p className="whitespace-pre-wrap text-sm text-body break-words">{note.text}</p>
                  <p className="mt-1 text-xs text-muted">{formatDate(note.createdAt)}</p>
                </div>
                <button
                  type="button"
                  className="btn-ghost shrink-0 self-start text-xs"
                  aria-label={t('notesTags.deleteNoteAria')}
                  disabled={saveMetaMut.isPending}
                  onClick={() => handleDeleteNote(note.id)}
                >
                  {t('common.delete')}
                </button>
              </li>
            ))}
          </ul>
        )}
        <form onSubmit={handleAddNote} className="mt-3 space-y-2">
          <label htmlFor={noteInputId} className="block text-sm font-semibold text-ink">
            {t('notesTags.noteInputLabel')}
          </label>
          <textarea
            id={noteInputId}
            rows={3}
            className="input w-full"
            value={noteDraft}
            onChange={(e) => setNoteDraft(e.target.value)}
            placeholder={t('notesTags.notePlaceholder')}
            disabled={saveMetaMut.isPending}
          />
          <button
            type="submit"
            className="btn-primary min-h-touch"
            disabled={saveMetaMut.isPending || !noteDraft.trim()}
          >
            {saveMetaMut.isPending ? t('common.saving') : t('notesTags.saveNoteButton')}
          </button>
        </form>
      </div>
    </section>
  );
}
