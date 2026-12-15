import { ApiError } from '../../lib/api';

/** Plain-words message for a Gmail connect failure caused by Gmail not
 * being set up yet. The backend may still return its raw setup detail
 * (setting names, stored secret names) — those are never shown to the
 * user. A backend message that is already plain words is rendered as
 * it came back. */
export const GMAIL_NOT_SET_UP_MESSAGE =
  "Gmail isn't set up yet — the account owner needs to finish the Gmail setup before you can connect.";
const RAW_SETUP_DETAIL = /environment variable|env var|\bsecret\b|\bvault\b|[A-Z][A-Z0-9]{2,}_[A-Z0-9_]+/;
export function gmailConnectErrorMessage(e: unknown): string {
  if (e instanceof ApiError && RAW_SETUP_DETAIL.test(e.message)) return GMAIL_NOT_SET_UP_MESSAGE;
  if (e instanceof ApiError) return e.message;
  return 'Could not start Gmail connect.';
}
