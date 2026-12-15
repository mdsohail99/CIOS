export function Skeleton({
  lines = 1,
  height = 16,
  className = '',
}: {
  lines?: number;
  height?: number;
  className?: string;
}) {
  return (
    <div className={`space-y-2 ${className}`} aria-hidden="true">
      {Array.from({ length: Math.max(1, lines) }, (_, idx) => (
        <div
          key={idx}
          className="animate-pulse rounded"
          style={{
            height: `${height}px`,
            width: idx === lines - 1 && lines > 1 ? '72%' : '100%',
            background: 'var(--color-surface-muted)',
          }}
        />
      ))}
    </div>
  );
}
