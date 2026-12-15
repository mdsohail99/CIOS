import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError } from '../../../lib/api';
import { formatDateTime } from '@cios/design-system';
import { OUTREACH_STATUSES, type Application, type Contact, type OutreachStatus } from '../../../lib/types';

const STATUS_LABEL: Record<OutreachStatus, string> = {
  'not-contacted': 'Not contacted',
  drafted: 'Drafted',
  sent: 'Sent',
  replied: 'Replied',
  meeting: 'Meeting',
  closed: 'Closed',
};

function LinkedInMark() {
  return (
    <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">
      <path d="M20.45 20.45h-3.56v-5.57c0-1.33-.02-3.04-1.85-3.04-1.85 0-2.14 1.45-2.14 2.94v5.67H9.35V9h3.41v1.56h.05a3.74 3.74 0 0 1 3.37-1.85c3.6 0 4.27 2.37 4.27 5.46v6.28zM5.34 7.43a2.06 2.06 0 1 1 0-4.13 2.06 2.06 0 0 1 0 4.13zM7.12 20.45H3.55V9h3.57v11.45z" />
    </svg>
  );
}

const EMPTY_FORM = {
  name: '',
  role: '',
  company: '',
  linkedinUrl: '',
  email: '',
  tagsText: '',
  notes: '',
  outreachStatus: 'not-contacted' as OutreachStatus,
  applicationId: '',
};

interface EditDraft {
  id: string;
  name: string;
  role: string;
  company: string;
  email: string;
  linkedinUrl: string;
  outreachStatus: OutreachStatus;
  tagsText: string;
  notes: string;
}

export function ContactsTab({ applications = [] }: { applications?: Application[] } = {}) {
  const { t } = useTranslation();
  const qc = useQueryClient();
  const [form, setForm] = useState(EMPTY_FORM);
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState<OutreachStatus | ''>('');
  const [editing, setEditing] = useState<EditDraft | null>(null);
  const [msg, setMsg] = useState('');
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const [expandedContactId, setExpandedContactId] = useState<string | null>(null);

  const contactsQ = useQuery({ queryKey: ['contacts'], queryFn: () => api.listContacts(), retry: false });
  const proposalsQ = useQuery({
    queryKey: ['contact-proposals', 'pending'],
    queryFn: () => api.listContactProposals('pending'),
    enabled: typeof api.listContactProposals === 'function',
    retry: false,
  });
  const activityQ = useQuery({
    queryKey: ['contact-activity', expandedContactId],
    queryFn: () => api.getContactActivity(expandedContactId ?? ''),
    enabled: Boolean(expandedContactId) && typeof api.getContactActivity === 'function',
    retry: false,
  });
  const invalidate = () => void qc.invalidateQueries({ queryKey: ['contacts'] });

  const confirmProposal = useMutation({
    mutationFn: (proposalId: string) => api.confirmContactProposal(proposalId),
    onSuccess: () => {
      setMsg(t('contacts.proposalConfirmed'));
      void qc.invalidateQueries({ queryKey: ['contact-proposals'] });
      invalidate();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('contacts.proposalError')),
  });

  const dismissProposal = useMutation({
    mutationFn: (proposalId: string) => api.dismissContactProposal(proposalId),
    onSuccess: () => {
      setMsg(t('contacts.proposalDismissed'));
      void qc.invalidateQueries({ queryKey: ['contact-proposals'] });
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : t('contacts.proposalError')),
  });

  const create = useMutation({
    mutationFn: () => {
      const tags = form.tagsText.split(',').map((s) => s.trim()).filter(Boolean);
      return api.createContact({
        name: form.name.trim(),
        role: form.role || null,
        company: form.company || null,
        linkedinUrl: form.linkedinUrl || null,
        email: form.email || null,
        outreachStatus: form.outreachStatus,
        ...(tags.length > 0 ? { tags } : {}),
        ...(form.notes.trim() ? { notes: form.notes.trim() } : {}),
        ...(form.applicationId ? { applicationId: form.applicationId } : {}),
      });
    },
    onSuccess: (c) => { setForm(EMPTY_FORM); setMsg(`Added ${c.name}.`); invalidate(); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not add that contact — nothing was saved.'),
  });

  const update = useMutation({
    mutationFn: ({ id, outreachStatus }: { id: string; outreachStatus: OutreachStatus }) =>
      api.updateContact(id, { outreachStatus }),
    onSuccess: () => { setMsg('Outreach status updated.'); invalidate(); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not update that contact.'),
  });

  const saveEdit = useMutation({
    mutationFn: (draft: EditDraft) =>
      api.updateContact(draft.id, {
        name: draft.name.trim(),
        role: draft.role.trim() || null,
        company: draft.company.trim() || null,
        email: draft.email.trim() || null,
        linkedinUrl: draft.linkedinUrl.trim() || null,
        outreachStatus: draft.outreachStatus,
        tags: draft.tagsText.split(',').map((s) => s.trim()).filter(Boolean),
        notes: draft.notes.trim() || null,
      }),
    onSuccess: (updated) => {
      setEditing(null);
      setMsg(t('contacts.updatedToast', { name: updated.name }));
      invalidate();
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not update that contact.'),
  });

  const remove = useMutation({
    mutationFn: (id: string) => api.deleteContact(id),
    onSuccess: () => { setConfirmDelete(null); setMsg('Contact deleted.'); invalidate(); },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not delete that contact.'),
  });

  const contacts: Contact[] = useMemo(() => contactsQ.data ?? [], [contactsQ.data]);

  const filteredContacts = useMemo(() => {
    const q = search.trim().toLowerCase();
    return contacts.filter((c) => {
      if (statusFilter && c.outreachStatus !== statusFilter) return false;
      if (!q) return true;
      const haystack = [c.name, c.role, c.company, c.email, c.notes, ...(c.tags ?? [])]
        .filter(Boolean)
        .join(' ')
        .toLowerCase();
      return haystack.includes(q);
    });
  }, [contacts, search, statusFilter]);

  function openEditModal(c: Contact) {
    setEditing({
      id: c.id,
      name: c.name,
      role: c.role ?? '',
      company: c.company ?? '',
      email: c.email ?? '',
      linkedinUrl: c.linkedinUrl ?? '',
      outreachStatus: c.outreachStatus,
      tagsText: (c.tags ?? []).join(', '),
      notes: c.notes ?? '',
    });
  }

  const proposals = proposalsQ.data ?? [];

  return (
    <section aria-labelledby="contacts-heading" className="mt-6">
      <h2 id="contacts-heading" className="text-lg font-semibold text-ink">{t('applications.contactsHeading')}</h2>
      <p className="mt-1 text-sm text-muted">{t('applications.contactsSubtitle')}</p>

      {proposals.length > 0 && (
        <section aria-labelledby="contact-proposals-heading" className="card mt-4 p-5">
          <h3 id="contact-proposals-heading" className="text-base font-semibold text-ink">{t('contacts.proposalsHeading')}</h3>
          <p className="mt-1 text-xs text-muted">{t('contacts.proposalsSubtitle')}</p>
          <ul className="mt-3 divide-y border-t border-subtle">
            {proposals.map((p) => (
              <li key={p.id} className="flex flex-wrap items-center justify-between gap-3 py-3 first:pt-2.5 last:pb-0">
                <div className="min-w-0 flex-1 text-sm">
                  <p className="font-semibold text-ink break-words">{p.name ?? p.email ?? p.id}</p>
                  <p className="text-xs text-muted break-words">
                    {[p.role, p.company, p.email, p.source].filter(Boolean).join(' · ')}
                  </p>
                </div>
                <div className="flex shrink-0 flex-wrap gap-2">
                  <button
                    type="button"
                    className="btn-primary px-3 py-1 text-xs"
                    disabled={confirmProposal.isPending || dismissProposal.isPending}
                    onClick={() => confirmProposal.mutate(p.id)}
                  >
                    {t('contacts.confirmProposal')}
                  </button>
                  <button
                    type="button"
                    className="btn-secondary px-3 py-1 text-xs"
                    disabled={confirmProposal.isPending || dismissProposal.isPending}
                    onClick={() => dismissProposal.mutate(p.id)}
                  >
                    {t('contacts.dismissProposal')}
                  </button>
                </div>
              </li>
            ))}
          </ul>
        </section>
      )}

      <form className="card mt-4 p-5" onSubmit={(e) => { e.preventDefault(); if (form.name.trim()) create.mutate(); }}>
        <h3 className="text-base font-semibold text-ink">{t('applications.addContactHeading')}</h3>
        <div className="mt-3 grid gap-3 sm:grid-cols-2">
          <label className="block text-sm font-semibold text-ink">Name <span aria-hidden="true" className="text-error">*</span>
            <input className="input mt-1 font-normal" required placeholder="e.g. Dana Chen" value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })} />
          </label>
          <label className="block text-sm font-semibold text-ink">Role
            <input className="input mt-1 font-normal" placeholder="e.g. Talent Lead" value={form.role}
              onChange={(e) => setForm({ ...form, role: e.target.value })} />
          </label>
          <label className="block text-sm font-semibold text-ink">Company
            <input className="input mt-1 font-normal" placeholder="e.g. Acme Corp" value={form.company}
              onChange={(e) => setForm({ ...form, company: e.target.value })} />
          </label>
          <label className="block text-sm font-semibold text-ink">Email
            <input dir="ltr" className="input mt-1 font-normal" type="email" placeholder="dana@acme.com" value={form.email}
              onChange={(e) => setForm({ ...form, email: e.target.value })} />
          </label>
          <label className="block text-sm font-semibold text-ink">LinkedIn URL
            <input dir="ltr" className="input mt-1 font-normal" type="url" placeholder="https://linkedin.com/in/..." value={form.linkedinUrl}
              onChange={(e) => setForm({ ...form, linkedinUrl: e.target.value })} />
          </label>
          <label className="block text-sm font-semibold text-ink">Outreach status
            <select className="input mt-1 font-normal" value={form.outreachStatus}
              onChange={(e) => setForm({ ...form, outreachStatus: e.target.value as OutreachStatus })}>
              {OUTREACH_STATUSES.map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
            </select>
          </label>
          <label className="block text-sm font-semibold text-ink">{t('contacts.tagsLabel')}
            <input className="input mt-1 font-normal" placeholder={t('contacts.tagsPlaceholder')} value={form.tagsText}
              onChange={(e) => setForm({ ...form, tagsText: e.target.value })} />
          </label>
          <label className="block text-sm font-semibold text-ink">Linked application (optional)
            <select className="input mt-1 font-normal" value={form.applicationId}
              onChange={(e) => setForm({ ...form, applicationId: e.target.value })}>
              <option value="">None — general networking contact</option>
              {applications.map((a) => (
                <option key={a.id} value={a.id}>{a.job?.title ?? a.jobId}{a.job?.company ? ` — ${a.job.company}` : ''}</option>
              ))}
            </select>
          </label>
          <label className="block text-sm font-semibold text-ink sm:col-span-2">{t('contacts.notesLabel')}
            <textarea rows={2} className="input mt-1 font-normal" placeholder={t('contacts.notesPlaceholder')} value={form.notes}
              onChange={(e) => setForm({ ...form, notes: e.target.value })} />
          </label>
        </div>
        <button type="submit" className="btn-primary mt-4" disabled={create.isPending || !form.name.trim()}>
          {create.isPending ? t('applications.adding') : t('applications.addContactButton')}
        </button>
      </form>

      {msg && <p role="status" className="mt-3 text-sm font-semibold">{msg}</p>}

      {contacts.length > 0 && (
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <div className="min-w-48 flex-1">
            <label htmlFor="contacts-search" className="sr-only">{t('contacts.searchLabel')}</label>
            <input
              id="contacts-search"
              type="search"
              className="input w-full"
              placeholder={t('contacts.searchPlaceholder')}
              value={search}
              onChange={(e) => setSearch(e.target.value)}
            />
          </div>
          <div>
            <label htmlFor="contacts-status-filter" className="sr-only">{t('contacts.filterStatusLabel')}</label>
            <select
              id="contacts-status-filter"
              className="input"
              aria-label={t('contacts.filterStatusLabel')}
              value={statusFilter}
              onChange={(e) => setStatusFilter(e.target.value as OutreachStatus | '')}
            >
              <option value="">{t('contacts.allOutreachStatuses')}</option>
              {OUTREACH_STATUSES.map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
            </select>
          </div>
        </div>
      )}

      {contactsQ.isPending ? <p role="status" className="mt-4 text-sm">Loading contacts…</p>
        : contacts.length === 0 ? (
          <p className="mt-4 text-sm text-muted">No contacts yet — add the recruiter or hiring manager you&apos;re talking to.</p>
        ) : filteredContacts.length === 0 ? (
          <p className="mt-4 text-sm text-muted">{t('contacts.noMatches')}</p>
        ) : (
          <ul className="mt-4 space-y-3">
            {filteredContacts.map((c) => (
              <li key={c.id} className="card p-4">
                <div className="flex flex-wrap items-start justify-between gap-3">
                  <div className="min-w-0 flex-1">
                    <p className="font-semibold text-ink break-words">{c.name}</p>
                    <p className="text-sm break-words text-muted">
                      {[c.role, c.company].filter(Boolean).join(' · ') || 'No role or company recorded'}
                    </p>
                    <div className="mt-2 flex flex-wrap items-center gap-3 text-sm">
                      {c.email && <a dir="ltr" className="underline break-all" href={`mailto:${c.email}`}>{c.email}</a>}
                      {c.linkedinUrl && (
                        <a className="inline-flex items-center gap-1 underline" href={c.linkedinUrl}
                          target="_blank" rel="noreferrer noopener"
                          aria-label={`LinkedIn profile for ${c.name}`}>
                          <LinkedInMark /> LinkedIn
                        </a>
                      )}
                    </div>
                    {c.notes && (
                      <p className="mt-2 whitespace-pre-wrap break-words text-xs text-muted">{c.notes}</p>
                    )}
                    {c.tags.length > 0 && (
                      <ul className="mt-2 flex flex-wrap gap-1.5" aria-label="Tags">
                        {c.tags.map((tag) => (
                          <li key={tag} className="rounded-full px-2 py-0.5 text-xs"
                            style={{ background: 'var(--color-surface-muted)', color: 'var(--color-text-muted)' }}>{tag}</li>
                        ))}
                      </ul>
                    )}
                  </div>
                  <div className="shrink-0">
                    <label className="block text-xs font-semibold text-muted">
                      <span className="sr-only">Outreach status for {c.name}</span>
                      <select className="input" value={c.outreachStatus} aria-label={`Outreach status for ${c.name}`}
                        onChange={(e) => update.mutate({ id: c.id, outreachStatus: e.target.value as OutreachStatus })}>
                        {OUTREACH_STATUSES.map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
                      </select>
                    </label>
                  </div>
                </div>
                <div className="mt-3 flex flex-wrap gap-2">
                  <button
                    type="button"
                    className="btn-secondary text-xs"
                    onClick={() => openEditModal(c)}
                  >
                    {t('contacts.editButton')}
                  </button>
                  {typeof api.getContactActivity === 'function' && (
                    <button
                      type="button"
                      className="btn-soft text-xs"
                      aria-expanded={expandedContactId === c.id}
                      onClick={() => setExpandedContactId((prev) => (prev === c.id ? null : c.id))}
                    >
                      {expandedContactId === c.id ? t('contacts.activityToggleHide') : t('contacts.activityToggleShow')}
                    </button>
                  )}
                  {confirmDelete === c.id ? (
                    <>
                      <button type="button" className="btn-primary" disabled={remove.isPending}
                        onClick={() => remove.mutate(c.id)}>{t('trash.deletePermanentlyButton')}</button>
                      <button type="button" className="btn-ghost" onClick={() => setConfirmDelete(null)}>Keep</button>
                    </>
                  ) : (
                    <button type="button" className="btn-ghost" onClick={() => setConfirmDelete(c.id)}>Delete</button>
                  )}
                </div>
                {expandedContactId === c.id && (
                  <div className="mt-3 border-t border-subtle pt-3 text-xs">
                    {activityQ.isPending ? (
                      <p role="status" className="text-muted">{t('contacts.activityLoading')}</p>
                    ) : activityQ.isError ? (
                      <p role="alert" style={{ color: 'var(--color-error)' }}>
                        {activityQ.error instanceof ApiError ? activityQ.error.message : t('contacts.activityError')}
                      </p>
                    ) : (activityQ.data ?? []).length === 0 ? (
                      <p className="text-muted">{t('contacts.activityEmpty')}</p>
                    ) : (
                      <ul className="space-y-2">
                        {(activityQ.data ?? []).map((item) => (
                          <li key={item.id} className="flex flex-wrap items-baseline justify-between gap-2">
                            <span className="min-w-0 flex-1 text-ink break-words">
                              {item.summary ?? item.detail ?? item.note ?? item.action ?? item.type ?? item.kind ?? 'Activity'}
                            </span>
                            {item.createdAt && (
                              <span className="shrink-0 text-muted">{formatDateTime(item.createdAt)}</span>
                            )}
                          </li>
                        ))}
                      </ul>
                    )}
                  </div>
                )}
              </li>
            ))}
          </ul>
        )}

      {editing && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center p-4"
          style={{ background: 'var(--color-overlay)' }}
          role="presentation"
          onClick={(e) => { if (e.target === e.currentTarget && !saveEdit.isPending) setEditing(null); }}
        >
          <div
            role="dialog"
            aria-modal="true"
            aria-labelledby="edit-contact-title"
            data-testid="edit-contact-modal"
            className="card max-h-[90vh] w-full max-w-lg overflow-y-auto p-5"
            style={{ background: 'var(--color-surface)' }}
          >
            <h3 id="edit-contact-title" className="text-lg font-bold text-ink">{t('contacts.editHeading')}</h3>
            <form
              className="mt-4 space-y-3"
              onSubmit={(e) => {
                e.preventDefault();
                if (editing.name.trim()) saveEdit.mutate(editing);
              }}
            >
              <div className="grid gap-3 sm:grid-cols-2">
                <label className="block text-sm font-semibold text-ink">Name
                  <input className="input mt-1 font-normal" required value={editing.name}
                    onChange={(e) => setEditing({ ...editing, name: e.target.value })} />
                </label>
                <label className="block text-sm font-semibold text-ink">Role
                  <input className="input mt-1 font-normal" value={editing.role}
                    onChange={(e) => setEditing({ ...editing, role: e.target.value })} />
                </label>
                <label className="block text-sm font-semibold text-ink">Company
                  <input className="input mt-1 font-normal" value={editing.company}
                    onChange={(e) => setEditing({ ...editing, company: e.target.value })} />
                </label>
                <label className="block text-sm font-semibold text-ink">Email
                  <input dir="ltr" type="email" className="input mt-1 font-normal" value={editing.email}
                    onChange={(e) => setEditing({ ...editing, email: e.target.value })} />
                </label>
                <label className="block text-sm font-semibold text-ink">LinkedIn URL
                  <input dir="ltr" type="url" className="input mt-1 font-normal" value={editing.linkedinUrl}
                    onChange={(e) => setEditing({ ...editing, linkedinUrl: e.target.value })} />
                </label>
                <label className="block text-sm font-semibold text-ink">Outreach status
                  <select className="input mt-1 font-normal" value={editing.outreachStatus}
                    onChange={(e) => setEditing({ ...editing, outreachStatus: e.target.value as OutreachStatus })}>
                    {OUTREACH_STATUSES.map((s) => <option key={s} value={s}>{STATUS_LABEL[s]}</option>)}
                  </select>
                </label>
              </div>
              <label className="block text-sm font-semibold text-ink">{t('contacts.tagsLabel')}
                <input className="input mt-1 font-normal" value={editing.tagsText}
                  onChange={(e) => setEditing({ ...editing, tagsText: e.target.value })} />
              </label>
              <label className="block text-sm font-semibold text-ink">{t('contacts.notesLabel')}
                <textarea rows={3} className="input mt-1 font-normal" value={editing.notes}
                  onChange={(e) => setEditing({ ...editing, notes: e.target.value })} />
              </label>
              <div className="flex justify-end gap-2 pt-2">
                <button type="button" className="btn-secondary" disabled={saveEdit.isPending} onClick={() => setEditing(null)}>
                  {t('common.cancel')}
                </button>
                <button type="submit" className="btn-primary" disabled={saveEdit.isPending || !editing.name.trim()}>
                  {saveEdit.isPending ? t('common.saving') : t('contacts.saveChanges')}
                </button>
              </div>
            </form>
          </div>
        </div>
      )}
    </section>
  );
}
