// Re-export canonical types so app code imports from one place.
export * from '@cios/shared-types';

/** Sign-in provider (ADR-027): local / Clerk / Auth0, chosen by the
 * person setting up the install. Local is the default. */
export type AuthProviderId = 'local' | 'clerk' | 'auth0';
export type AuthProviderStatus = 'configured' | 'not_configured' | 'misconfigured';
export interface AuthProviderInfo {
  provider: AuthProviderId;
  /** Where the choice came from: setup (Settings), environment, or default. */
  source: 'setup' | 'environment' | 'default';
  status: AuthProviderStatus;
  detail: string;
  clerk: { issuer: string; jwksUrl: string; clientId: string; hasSecretKey: boolean };
  auth0: { domain: string; audience: string; jwksUrl: string; clientId: string; hasClientSecret: boolean };
  redirectUri: string;
  /** Where the login page sends the browser when the provider is external. */
  authorizeUrl: string | null;
  /** Keys found at the provider's key endpoint by the Test connection check. */
  jwksKeys?: number | null;
}
export interface AuthProviderSetInput {
  provider: AuthProviderId;
  clerkIssuer?: string;
  clerkJwksUrl?: string;
  clerkClientId?: string;
  clerkSecretKey?: string;
  auth0Domain?: string;
  auth0Audience?: string;
  auth0ClientId?: string;
  auth0ClientSecret?: string;
  redirectUri?: string;
}

export interface QaMemoryEntry {
  id: string;
  profileId: string | null;
  questionText: string;
  answerText: string;
  fieldCategory: string;
  source: string;
  confidence: number;
  useCount: number;
  createdAt: string | null;
  updatedAt: string | null;
}

export interface AgentPlaybookRule {
  id: string;
  profileId: string | null;
  atsFamily: string;
  domainPattern: string;
  ruleKey: string;
  rulePayload: Record<string, unknown>;
  wins: number;
  failures: number;
  lastOutcome: string | null;
  createdAt: string | null;
  updatedAt: string | null;
}
