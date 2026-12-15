import { useId, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import type { FollowUpTemplate, FollowUpTemplateRender } from '../../../lib/types';

export interface FollowUpTemplatesProps {
  company?: string;
  jobRole?: string;
  contactName?: string;
  appliedDate?: string | null;
}

export function FollowUpTemplates({
  company,
  jobRole,
  contactName,
  appliedDate,
}: FollowUpTemplatesProps) {
  const { t } = useTranslation();
  const qc = useQueryClient();

  const headingId = useId();
  const nameId = useId();
  const subjectId = useId();
  const bodyId = useId();
  const editNameId = useId();
  const editSubjectId = useId();
  const editBodyId = useId();

  const [name, setName] = useState('');
  const [subject, setSubject] = useState('');
  const [body, setBody] = useState('');
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState('');
  const [editSubject, setEditSubject] = useState('');
  const [editBody, setEditBody] = useState('');
  const [rendered, setRendered] = useState<{ templateId: string; data: FollowUpTemplateRender } | null>(null);
  const [statusMsg, setStatusMsg] = useState('');
  const [errorMsg, setErrorMsg] = useState('');

  const canLoad = typeof api.listFollowUpTemplates === 'function';

  const templatesQ = useQuery({
    queryKey: ['follow-up-templates'],
    queryFn: () => api.listFollowUpTemplates(),
    retry: false,
    enabled: canLoad,
  });

  const createMut = useMutation({
    mutationFn: () =>
      api.createFollowUpTemplate({
        name: name.trim(),
        subject: subject.trim(),
        body: body.trim(),
      }),
    onMutate: () => {
      setStatusMsg('');
      setErrorMsg('');
    },
    onSuccess: () => {
      setName('');
      setSubject('');
      setBody('');
      setStatusMsg(t('followUpTemplates.created'));
      void qc.invalidateQueries({ queryKey: ['follow-up-templates'] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('followUpTemplates.createFailed'));
    },
  });

  const updateMut = useMutation({
    mutationFn: (payload: { id: string; name: string; subject: string; body: string }) =>
      api.updateFollowUpTemplate(payload.id, {
        name: payload.name.trim(),
        subject: payload.subject.trim(),
        body: payload.body.trim(),
      }),
    onMutate: () => {
      setStatusMsg('');
      setErrorMsg('');
    },
    onSuccess: (_res, vars) => {
      setEditingId(null);
      setRendered((prev) => (prev?.templateId === vars.id ? null : prev));
      setStatusMsg(t('followUpTemplates.updated'));
      void qc.invalidateQueries({ queryKey: ['follow-up-templates'] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('followUpTemplates.updateFailed'));
    },
  });

  const deleteMut = useMutation({
    mutationFn: (id: string) => api.deleteFollowUpTemplate(id),
    onMutate: () => {
      setStatusMsg('');
      setErrorMsg('');
    },
    onSuccess: (_res, id) => {
      setStatusMsg(t('followUpTemplates.deleted'));
      setRendered((prev) => (prev?.templateId === id ? null : prev));
      void qc.invalidateQueries({ queryKey: ['follow-up-templates'] });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('followUpTemplates.deleteFailed'));
    },
  });

  const renderMut = useMutation({
    mutationFn: (id: string) =>
      api.renderFollowUpTemplate(id, {
        ...(company ? { company } : {}),
        ...(jobRole ? { role: jobRole } : {}),
        ...(contactName ? { contactName } : {}),
        ...(appliedDate ? { appliedDate } : {}),
      }),
    onMutate: () => {
      setStatusMsg('');
      setErrorMsg('');
    },
    onSuccess: (res, id) => {
      setRendered({ templateId: id, data: res });
    },
    onError: (err) => {
      setErrorMsg(err instanceof ApiError ? err.message : t('followUpTemplates.renderFailed'));
    },
  });

  function startEdit(tpl: FollowUpTemplate) {
    setErrorMsg('');
    setStatusMsg('');
    setEditingId(tpl.id);
    setEditName(tpl.name);
    setEditSubject(tpl.subject);
    setEditBody(tpl.body);
  }

  function handleSaveEdit(id: string) {
    if (!editName.trim() || !editSubject.trim() || !editBody.trim()) {
      setErrorMsg(t('followUpTemplates.requiredError'));
      return;
    }
    updateMut.mutate({ id, name: editName, subject: editSubject, body: editBody });
  }

  function handleCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim() || !subject.trim() || !body.trim()) {
      setErrorMsg(t('followUpTemplates.requiredError'));
      return;
    }
    createMut.mutate();
  }

  async function handleCopy() {
    if (!rendered) return;
    const text = `${rendered.data.subject}\n\n${rendered.data.body}`;
    try {
      await navigator.clipboard.writeText(text);
      setStatusMsg(t('followUpTemplates.copied'));
    } catch {
      setErrorMsg(t('followUpTemplates.copyFailed'));
    }
  }

  const templates: FollowUpTemplate[] = templatesQ.data ?? [];

  return (
    <section
      className="card mt-6 p-5"
      aria-labelledby={headingId}
      data-testid="follow-up-templates"
    >
      <h2 id={headingId} className="text-lg font-semibold text-ink">
        {t('followUpTemplates.heading')}
      </h2>
      <p className="mt-1 text-sm text-muted">{t('followUpTemplates.intro')}</p>

      <form
        onSubmit={handleCreate}
        className="mt-4 space-y-3 rounded-lg border border-border p-4"
        style={{ background: 'var(--color-surface-muted)' }}
      >
        <h3 className="text-sm font-semibold text-ink">{t('followUpTemplates.createHeading')}</h3>
        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
          <div className="min-w-0">
            <label htmlFor={nameId} className="block text-sm font-semibold text-ink">
              {t('followUpTemplates.nameLabel')}
            </label>
            <input
              id={nameId}
              type="text"
              className="input mt-1 min-h-touch w-full"
              value={name}
              onChange={(e) => setName(e.target.value)}
              placeholder={t('followUpTemplates.namePlaceholder')}
              disabled={createMut.isPending}
            />
          </div>
          <div className="min-w-0">
            <label htmlFor={subjectId} className="block text-sm font-semibold text-ink">
              {t('followUpTemplates.subjectLabel')}
            </label>
            <input
              id={subjectId}
              type="text"
              className="input mt-1 min-h-touch w-full"
              value={subject}
              onChange={(e) => setSubject(e.target.value)}
              placeholder={t('followUpTemplates.subjectPlaceholder')}
              disabled={createMut.isPending}
            />
          </div>
        </div>
        <div>
          <label htmlFor={bodyId} className="block text-sm font-semibold text-ink">
            {t('followUpTemplates.bodyLabel')}
          </label>
          <textarea
            id={bodyId}
            rows={3}
            className="input mt-1 w-full"
            value={body}
            onChange={(e) => setBody(e.target.value)}
            placeholder={t('followUpTemplates.bodyPlaceholder')}
            disabled={createMut.isPending}
          />
          <p className="mt-1.5 flex flex-wrap items-center gap-1.5 text-xs text-muted">
            <span>{t('followUpTemplates.placeholdersHint')}</span>
            <code className="rounded border border-border px-1.5 py-0.5 font-mono text-ink" dir="ltr">
              {'{{company}}'}
            </code>
            <code className="rounded border border-border px-1.5 py-0.5 font-mono text-ink" dir="ltr">
              {'{{role}}'}
            </code>
            <code className="rounded border border-border px-1.5 py-0.5 font-mono text-ink" dir="ltr">
              {'{{contactName}}'}
            </code>
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-3">
          <button
            type="submit"
            className="btn-primary min-h-touch"
            disabled={createMut.isPending}
          >
            {createMut.isPending ? t('followUpTemplates.saving') : t('followUpTemplates.saveButton')}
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

      {rendered && (
        <div
          className="mt-4 rounded-lg border border-border p-4"
          style={{ background: 'var(--color-surface-elevated, var(--color-surface))' }}
          data-testid="rendered-template-preview"
        >
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h3 className="text-sm font-semibold text-ink">{t('followUpTemplates.previewHeading')}</h3>
            <div className="flex flex-wrap gap-2">
              <button type="button" className="btn-secondary text-xs" onClick={() => void handleCopy()}>
                {t('followUpTemplates.copyButton')}
              </button>
              <button type="button" className="btn-ghost text-xs" onClick={() => setRendered(null)}>
                {t('common.close')}
              </button>
            </div>
          </div>
          <p className="mt-2 text-sm font-semibold text-ink">
            {t('followUpTemplates.subjectPrefix')} {rendered.data.subject}
          </p>
          <p className="mt-2 whitespace-pre-wrap text-sm text-body">{rendered.data.body}</p>
        </div>
      )}

      {templatesQ.isPending && canLoad ? (
        <p role="status" className="mt-4 text-sm text-muted">
          {t('followUpTemplates.loading')}
        </p>
      ) : templatesQ.isError ? (
        <p role="alert" className="mt-4 text-sm font-semibold" style={{ color: 'var(--color-error)' }}>
          {templatesQ.error instanceof ApiError
            ? templatesQ.error.message
            : t('followUpTemplates.loadFailed')}
        </p>
      ) : templates.length === 0 ? (
        <p className="mt-4 text-sm text-muted">{t('followUpTemplates.empty')}</p>
      ) : (
        <ul className="mt-4 space-y-3" aria-label={t('followUpTemplates.listAria')}>
          {templates.map((tpl) => {
            const isEditing = editingId === tpl.id;
            return (
              <li
                key={tpl.id}
                data-template-id={tpl.id}
                className="flex flex-col gap-3 rounded-lg border border-border p-4 sm:flex-row sm:items-start sm:justify-between"
              >
                {isEditing ? (
                  <div className="w-full space-y-3">
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                      <div className="min-w-0">
                        <label htmlFor={`${editNameId}-${tpl.id}`} className="block text-sm font-semibold text-ink">
                          {t('followUpTemplates.nameLabel')}
                        </label>
                        <input
                          id={`${editNameId}-${tpl.id}`}
                          type="text"
                          className="input mt-1 min-h-touch w-full"
                          value={editName}
                          onChange={(e) => setEditName(e.target.value)}
                          disabled={updateMut.isPending}
                        />
                      </div>
                      <div className="min-w-0">
                        <label htmlFor={`${editSubjectId}-${tpl.id}`} className="block text-sm font-semibold text-ink">
                          {t('followUpTemplates.subjectLabel')}
                        </label>
                        <input
                          id={`${editSubjectId}-${tpl.id}`}
                          type="text"
                          className="input mt-1 min-h-touch w-full"
                          value={editSubject}
                          onChange={(e) => setEditSubject(e.target.value)}
                          disabled={updateMut.isPending}
                        />
                      </div>
                    </div>
                    <div>
                      <label htmlFor={`${editBodyId}-${tpl.id}`} className="block text-sm font-semibold text-ink">
                        {t('followUpTemplates.bodyLabel')}
                      </label>
                      <textarea
                        id={`${editBodyId}-${tpl.id}`}
                        rows={3}
                        className="input mt-1 w-full"
                        value={editBody}
                        onChange={(e) => setEditBody(e.target.value)}
                        disabled={updateMut.isPending}
                      />
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        className="btn-primary min-h-touch text-xs"
                        disabled={updateMut.isPending}
                        onClick={() => handleSaveEdit(tpl.id)}
                      >
                        {updateMut.isPending ? t('common.saving') : t('common.save')}
                      </button>
                      <button
                        type="button"
                        className="btn-secondary min-h-touch text-xs"
                        disabled={updateMut.isPending}
                        onClick={() => setEditingId(null)}
                      >
                        {t('common.cancel')}
                      </button>
                    </div>
                  </div>
                ) : (
                  <>
                    <div className="min-w-0 flex-1 space-y-1">
                      <p className="font-semibold text-ink break-words">{tpl.name}</p>
                      <p className="text-sm font-medium text-body break-words">{tpl.subject}</p>
                      <p className="line-clamp-2 whitespace-pre-wrap text-xs text-muted break-words">
                        {tpl.body}
                      </p>
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-2">
                      <button
                        type="button"
                        className="btn-secondary min-h-touch text-xs"
                        disabled={renderMut.isPending}
                        onClick={() => renderMut.mutate(tpl.id)}
                      >
                        {renderMut.isPending ? t('followUpTemplates.rendering') : t('followUpTemplates.useButton')}
                      </button>
                      {typeof api.updateFollowUpTemplate === 'function' && (
                        <button
                          type="button"
                          className="btn-secondary min-h-touch text-xs"
                          aria-label={t('followUpTemplates.editAria', { name: tpl.name })}
                          onClick={() => startEdit(tpl)}
                        >
                          {t('common.edit')}
                        </button>
                      )}
                      <button
                        type="button"
                        className="btn-danger min-h-touch text-xs"
                        disabled={deleteMut.isPending}
                        aria-label={t('followUpTemplates.deleteAria', { name: tpl.name })}
                        onClick={() => deleteMut.mutate(tpl.id)}
                      >
                        {t('common.delete')}
                      </button>
                    </div>
                  </>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}
