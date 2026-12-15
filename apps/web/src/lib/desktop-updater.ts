export interface AvailableUpdateInfo {
  version: string;
  currentVersion?: string;
  body?: string | null;
}

export type DesktopUpdateCheckResult =
  | { kind: 'web' }
  | { kind: 'disabled'; reason?: string }
  | { kind: 'upToDate'; currentVersion?: string }
  | ({ kind: 'available' } & AvailableUpdateInfo);

interface TauriInternalsLike {
  invoke?: (cmd: string, args?: Record<string, unknown>) => Promise<unknown>;
}

export function getTauriInternals(): TauriInternalsLike | undefined {
  if (typeof window === 'undefined' || !('__TAURI_INTERNALS__' in window)) {
    return undefined;
  }
  return (window as unknown as { __TAURI_INTERNALS__?: TauriInternalsLike }).__TAURI_INTERNALS__;
}

export function isDesktopRuntime(): boolean {
  return Boolean(getTauriInternals());
}

let cachedStartupCheck: Promise<AvailableUpdateInfo | null> | null = null;

export function resetDesktopUpdateCache(): void {
  cachedStartupCheck = null;
}

export async function checkForUpdate(): Promise<DesktopUpdateCheckResult> {
  const internals = getTauriInternals();
  if (!internals) {
    return { kind: 'web' };
  }
  if (typeof internals.invoke !== 'function') {
    return { kind: 'disabled' };
  }

  try {
    const res = await internals.invoke('check_for_update');
    if (!res || typeof res !== 'object') {
      return { kind: 'disabled' };
    }
    const payload = res as {
      kind?: string;
      available?: boolean;
      version?: string;
      currentVersion?: string;
      body?: string | null;
      reason?: string;
    };
    if (
      (payload.kind === 'available' || payload.available === true) &&
      typeof payload.version === 'string' &&
      payload.version.trim()
    ) {
      return {
        kind: 'available',
        version: payload.version.trim(),
        currentVersion: typeof payload.currentVersion === 'string' ? payload.currentVersion.trim() : undefined,
        body: typeof payload.body === 'string' && payload.body.trim() ? payload.body.trim() : null,
      };
    }
    if (payload.kind === 'upToDate' || payload.available === false) {
      return {
        kind: 'upToDate',
        currentVersion: typeof payload.currentVersion === 'string' ? payload.currentVersion.trim() : undefined,
      };
    }
    return {
      kind: 'disabled',
      reason: typeof payload.reason === 'string' ? payload.reason : undefined,
    };
  } catch {
    return { kind: 'disabled' };
  }
}

export function checkForUpdateOnStartup(): Promise<AvailableUpdateInfo | null> {
  if (!isDesktopRuntime()) {
    return Promise.resolve(null);
  }
  if (!cachedStartupCheck) {
    cachedStartupCheck = checkForUpdate()
      .then((res) => (res.kind === 'available'
        ? { version: res.version, currentVersion: res.currentVersion, body: res.body }
        : null))
      .catch(() => null);
  }
  return cachedStartupCheck;
}

export async function installUpdate(): Promise<void> {
  const internals = getTauriInternals();
  if (typeof internals?.invoke !== 'function') {
    throw new Error('Desktop updater bridge is unavailable.');
  }
  await internals.invoke('install_update');
}
