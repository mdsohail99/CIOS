export function StatCard({
  label,
  value,
  hint,
  onClick,
}: {
  label: string;
  value: string | number;
  hint?: string;
  onClick?: () => void;
}) {
  if (onClick) {
    return (
      <button
        type="button"
        onClick={onClick}
        className="card min-w-0 p-4 text-start transition-colors hover:bg-surface-muted lg:p-5"
      >
        <p className="truncate text-sm font-medium text-muted">{label}</p>
        <p className="mt-1 truncate text-2xl font-bold text-ink lg:text-3xl">{value}</p>
        {/* Hint wraps instead of truncating: "1 prepared — not sent yet"
            was cut to "1 prepared — not sen…" at 390px (QA round 2, M8). */}
        {hint && <p className="mt-1 break-words text-xs leading-snug text-muted">{hint}</p>}
      </button>
    );
  }
  return (
    <div className="card min-w-0 p-4 lg:p-5">
      <p className="truncate text-sm font-medium text-muted">{label}</p>
      <p className="mt-1 truncate text-2xl font-bold text-ink lg:text-3xl">{value}</p>
      {/* Hint wraps instead of truncating: "1 prepared — not sent yet"
          was cut to "1 prepared — not sen…" at 390px (QA round 2, M8). */}
      {hint && <p className="mt-1 break-words text-xs leading-snug text-muted">{hint}</p>}
    </div>
  );
}
