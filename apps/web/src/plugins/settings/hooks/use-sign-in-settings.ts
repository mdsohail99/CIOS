import { useEffect, useRef, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { api, ApiError } from '../../../lib/api';
import type { AuthProviderId } from '../../../lib/types';
import type { SetMsg, SetSavedSection } from '../types';
import type { SettingsQueries } from './use-settings-queries';

export type SignInSettingsModel = ReturnType<typeof useSignInSettings>;

export function useSignInSettings({ queries, setMsg, setSavedSection }: { queries: SettingsQueries; setMsg: SetMsg; setSavedSection: SetSavedSection }) {
  const qc = useQueryClient();
  const { authProviderQ } = queries;
  // Sign-in provider (ADR-027): the install's provider choice and the
  // fields each provider needs. Secrets are typed here, sent once, and
  // never shown again — they are never prefilled from the server.
  const [authProvider, setAuthProvider] = useState<AuthProviderId>('local');
  const [clerkIssuer, setClerkIssuer] = useState('');
  const [clerkJwksUrl, setClerkJwksUrl] = useState('');
  const [clerkClientId, setClerkClientId] = useState('');
  const [clerkSecretKey, setClerkSecretKey] = useState('');
  const [auth0Domain, setAuth0Domain] = useState('');
  const [auth0Audience, setAuth0Audience] = useState('');
  const [auth0ClientId, setAuth0ClientId] = useState('');
  const [auth0ClientSecret, setAuth0ClientSecret] = useState('');
  const [authRedirectUri, setAuthRedirectUri] = useState('');
  const [authDirty, setAuthDirty] = useState(false);
  const authDirtyRef = useRef(false);
  function markAuthDirty() { authDirtyRef.current = true; setAuthDirty(true); }
  useEffect(() => {
    // Prefill from the server, but never over an edit the user already
    // made while the data was loading (same guard as Profile).
    if (authProviderQ.data && !authDirtyRef.current) {
      const d = authProviderQ.data;
      setAuthProvider(d.provider);
      setClerkIssuer(d.clerk.issuer); setClerkJwksUrl(d.clerk.jwksUrl); setClerkClientId(d.clerk.clientId);
      setAuth0Domain(d.auth0.domain); setAuth0Audience(d.auth0.audience); setAuth0ClientId(d.auth0.clientId);
      setAuthRedirectUri(d.redirectUri);
    }
  }, [authProviderQ.data]);
  // Sign-in provider (ADR-027): saving sends the fields for the chosen
  // provider; a secret is sent only when typed (an empty secret field
  // leaves the stored secret alone), and the fields are cleared from
  // the form after a save so a secret is never left on screen.
  const saveAuthProvider = useMutation({
    mutationFn: () => api.setAuthProvider?.({
      provider: authProvider,
      clerkIssuer, clerkJwksUrl, clerkClientId,
      ...(clerkSecretKey.trim() ? { clerkSecretKey: clerkSecretKey.trim() } : {}),
      auth0Domain, auth0Audience, auth0ClientId,
      ...(auth0ClientSecret.trim() ? { auth0ClientSecret: auth0ClientSecret.trim() } : {}),
      redirectUri: authRedirectUri,
    }) ?? Promise.resolve(null),
    onSuccess: (d) => {
      if (d) qc.setQueryData(['auth-provider'], d);
      authDirtyRef.current = false; setAuthDirty(false);
      setClerkSecretKey(''); setAuth0ClientSecret('');
      setSavedSection('sign-in'); setMsg('Sign-in provider saved.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not save the sign-in provider.'),
  });
  // Test connection actually reaches the provider's key endpoint —
  // the status line alone only checks that fields are present.
  const testAuthProvider = useMutation({
    mutationFn: () => api.testAuthProvider?.() ?? Promise.resolve(null),
    onSuccess: (d) => {
      if (!d) return;
      qc.setQueryData(['auth-provider'], d);
      setMsg(d.status === 'configured'
        ? `Reached the provider — ${d.jwksKeys ?? 0} signing keys found.`
        : d.detail);
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not test the provider connection.'),
  });
  // Remove the stored secret for an external sign-in provider
  // (owner only). Saving with an empty secret field leaves the stored
  // secret alone, so this is the only way to remove one. The returned
  // provider state is written straight into the cache, so the section
  // shows "No secret stored" immediately after removal.
  const revokeAuthSecret = useMutation({
    mutationFn: (provider: AuthProviderId) => api.revokeAuthProviderSecret(provider),
    onSuccess: (d) => {
      qc.setQueryData(['auth-provider'], d);
      setMsg('Sign-in secret removed. No secret is stored for this provider now.');
    },
    onError: (e) => setMsg(e instanceof ApiError ? e.message : 'Could not remove the sign-in secret.'),
  });

  return {
    authProvider, setAuthProvider, clerkIssuer, setClerkIssuer, clerkJwksUrl, setClerkJwksUrl,
    clerkClientId, setClerkClientId, clerkSecretKey, setClerkSecretKey,
    auth0Domain, setAuth0Domain, auth0Audience, setAuth0Audience, auth0ClientId, setAuth0ClientId,
    auth0ClientSecret, setAuth0ClientSecret, authRedirectUri, setAuthRedirectUri,
    authDirty, markAuthDirty, saveAuthProvider, testAuthProvider, revokeAuthSecret,
  };
}
