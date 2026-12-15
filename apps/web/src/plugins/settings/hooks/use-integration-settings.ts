import { useMutation, useQueryClient } from '@tanstack/react-query';
import type { ImapConnectInput } from '@cios/shared-types';
import { api, ApiError } from '../../../lib/api';
import type { SetMsg } from '../types';
import { gmailConnectErrorMessage } from '../gmail-errors';

export type IntegrationSettingsModel = ReturnType<typeof useIntegrationSettings>;

export function useIntegrationSettings({ setMsg }: { setMsg: SetMsg }) {
  const qc = useQueryClient();
  // Gmail OAuth (real per-user connect — NOT the MCP directory
  // toggle, which never touched the OAuth token). Connect fetches the
  // Google consent URL with the user's Bearer token, then opens it in
  // a new tab: the user signs in to their own Gmail account there.
  // Disconnect revokes that user's token at Google and clears only
  // their vault entry.
  const connectGmail = useMutation({
    mutationFn: () => api.getGmailConnectUrl(),
    onSuccess: ({ authUrl }) => {
      window.open(authUrl, '_blank', 'noopener,noreferrer');
      setMsg('Google sign-in opened in a new tab — sign in to your Gmail account and allow reading and sending, then return here.');
    },
    onError: (e) => setMsg(gmailConnectErrorMessage(e)),
  });
  const disconnectGmail = useMutation({
    mutationFn: () => api.disconnectGmail(),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['gmail-status'] });
      setMsg('Gmail disconnected. Your Gmail token was revoked at Google and removed from the vault.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not disconnect Gmail.'),
  });
  // Google Calendar OAuth (per-user, calendar.events scope only):
  // connect fetches the Google consent URL, then opens it in a new
  // tab — the user signs in to their own Google account there.
  // Disconnect revokes that user's calendar token at Google and
  // clears only their vault entry. Stored local events stay visible
  // in Interviews and can be pushed again after reconnecting.
  const connectCalendar = useMutation({
    mutationFn: () => api.getCalendarConnectUrl?.() ?? Promise.resolve({ authUrl: '' }),
    onSuccess: ({ authUrl }) => {
      if (!authUrl) { setMsg('Calendar sign-in could not be started.'); return; }
      window.open(authUrl, '_blank', 'noopener,noreferrer');
      setMsg('Google sign-in opened in a new tab — sign in to your Google account and allow calendar access, then return here.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not start Calendar sign-in.'),
  });
  const disconnectCalendar = useMutation({
    mutationFn: () => api.disconnectCalendar?.() ?? Promise.resolve({ connected: false }),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['calendar-status'] });
      setMsg('Calendar disconnected. Your calendar token was revoked at Google and removed from the vault.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not disconnect Calendar.'),
  });
  // Data export: downloads a file with only this user's data (no secrets,
  // no other user's rows). Delete-all: confirmed in the dialog below,
  // then the server deletes only this user's rows — shared job listings
  // are never deleted, audit entries are kept as accountability records.
  const exportData = useMutation({
    mutationFn: () => api.exportMyData(),
    onSuccess: () => setMsg('Your data export downloaded. It contains only your data — no secrets, and no other user’s data.'),
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not export your data.'),
  });
  const deleteAllData = useMutation({
    mutationFn: () => api.deleteAllMyData(),
    onSuccess: (r) => {
      void qc.invalidateQueries();
      setMsg(r.alreadyDeleted
        ? 'Your data was already deleted — there was nothing left to delete.'
        : 'All your data was deleted. Shared jobs were not deleted, and a record of the deletion was kept so it can be checked later.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not delete your data.'),
  });

  const connectOutlook = useMutation({
    mutationFn: () => api.getOutlookConnectUrl?.() ?? Promise.resolve({ authUrl: '' }),
    onSuccess: ({ authUrl }) => {
      if (!authUrl) {
        setMsg('Outlook sign-in could not be started.');
        return;
      }
      window.open(authUrl, '_blank', 'noopener,noreferrer');
      setMsg('Microsoft sign-in opened in a new tab — sign in to your Outlook account and allow reading, then return here.');
    },
    onError: (e) => {
      if (e instanceof ApiError && /environment variable|env var|\bsecret\b|\bvault\b|[A-Z][A-Z0-9]{2,}_[A-Z0-9_]+/.test(e.message)) {
        setMsg("Outlook isn't set up yet — the account owner needs to finish the Outlook setup before you can connect.");
        return;
      }
      setMsg(e instanceof ApiError ? e.message : 'Could not start Outlook connect.');
    },
  });

  const connectImap = useMutation({
    mutationFn: (input: ImapConnectInput) => api.connectImapAccount(input),
    onSuccess: (acc) => {
      void qc.invalidateQueries({ queryKey: ['email-accounts'] });
      setMsg(`Connected IMAP inbox (${acc.email}).`);
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not connect IMAP account.'),
  });

  const syncEmailAccount = useMutation({
    mutationFn: (accountId: string) => api.syncEmail(accountId),
    onSuccess: (res) => {
      void qc.invalidateQueries({ queryKey: ['email-accounts'] });
      void qc.invalidateQueries({ queryKey: ['email-updates'] });
      if (res.errors && res.errors.length > 0) {
        setMsg(`Sync completed with warnings: ${res.errors[0]}`);
      } else {
        setMsg(`Email synced (${res.emailsProcessed} processed, ${res.updatesAwaitingConfirmation} awaiting confirmation).`);
      }
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not sync email account.'),
  });

  const testImapAccount = useMutation({
    mutationFn: (accountId: string) => api.testImapAccount(accountId),
    onSuccess: (res) => {
      void qc.invalidateQueries({ queryKey: ['email-accounts'] });
      if (res.ok) {
        setMsg('IMAP connection test succeeded.');
      } else {
        setMsg(res.error || 'IMAP connection test failed.');
      }
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'IMAP connection test failed.'),
  });

  const disconnectEmailAccount = useMutation({
    mutationFn: (accountId: string) => api.deleteEmailAccount(accountId),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ['email-accounts'] });
      setMsg('Email account disconnected and its vault credentials were removed.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not disconnect email account.'),
  });

  return {
    connectGmail,
    disconnectGmail,
    connectCalendar,
    disconnectCalendar,
    exportData,
    deleteAllData,
    connectOutlook,
    connectImap,
    syncEmailAccount,
    testImapAccount,
    disconnectEmailAccount,
  };
}
