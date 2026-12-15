export function EmptyState({
  title,
  body,
  action,
  flat = false,
}: {
  title: string;
  body: string;
  action?: React.ReactNode;
  flat?: boolean;
}) {
  return (
    <div
      className={flat ? 'border-t border-subtle py-8 text-center' : 'card p-8 text-center'}
      role="status"
    >
      <h2 className="text-lg font-semibold text-ink">{title}</h2>
      {body && <p className="mt-2 text-sm text-muted">{body}</p>}
      {action && <div className="mt-4 flex justify-center">{action}</div>}
    </div>
  );
}
export function BackendOffline({ onRetry }: { onRetry?: () => void }) {
  // The desktop shell injects its own error text (e.g. the port-conflict
  // remedy) at runtime; a packaged user cannot act on "start the backend".
  const detail = (globalThis as { __CIOS_RUNTIME__?: { backendDetail?: string } })
    .__CIOS_RUNTIME__?.backendDetail;
  return (
    <EmptyState
      title="Backend not reachable"
      body={
        detail ||
        'CIOS needs its backend (http://127.0.0.1:8000) for jobs, applications and settings. Start the backend and refresh.'
      }
      action={onRetry ? <button type="button" className="btn-primary" onClick={onRetry}>Retry</button> : undefined}
    />
  );
}
