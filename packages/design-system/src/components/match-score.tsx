export interface MatchScoreLabels {
  strong?: string;
  good?: string;
  fair?: string;
  low?: string;
  noScore?: string;
  ariaLabel?: string;
}

export function MatchScore({
  score,
  size = 'md',
  labels,
}: {
  score: number | null;
  size?: 'sm' | 'md';
  labels?: MatchScoreLabels;
}) {
  if (score == null) return <span className="text-sm text-muted">{labels?.noScore ?? 'No score yet'}</span>;
  const bandKey = score >= 80 ? 'strong' : score >= 60 ? 'good' : score >= 40 ? 'fair' : 'low';
  const fallbackBand = bandKey === 'strong' ? 'Strong' : bandKey === 'good' ? 'Good' : bandKey === 'fair' ? 'Fair' : 'Low';
  const band = labels?.[bandKey] ?? fallbackBand;
  const color = score >= 80 ? 'var(--color-success)' : score >= 60 ? 'var(--color-accent-strong)' : score >= 40 ? 'var(--color-warning)' : 'var(--color-error)';
  const px = size === 'sm' ? 40 : 56;
  return (
    <span
      className="inline-flex items-center gap-2"
      role="img"
      aria-label={labels?.ariaLabel ?? `Match score ${score} percent, ${band}`}
    >
      <svg width={px} height={px} viewBox="0 0 56 56" aria-hidden="true">
        <circle cx="28" cy="28" r="24" fill="none" stroke="var(--color-border)" strokeWidth="6" />
        <circle cx="28" cy="28" r="24" fill="none" stroke={color} strokeWidth="6" strokeLinecap="round"
          strokeDasharray={`${(score / 100) * 150.8} 150.8`} transform="rotate(-90 28 28)" />
        <text x="28" y="32" textAnchor="middle" fontSize="13" fontWeight="700" fill="var(--color-ink)">{score}%</text>
      </svg>
      <span className="text-xs font-semibold" style={{ color }}>{band}</span>
    </span>
  );
}
