import { BrandLogo } from '../../../components/icons/brand-logo';

const PROVIDER_META: Record<string, { label: string; logo: string }> = {
  gmail: { label: 'Gmail', logo: 'gmail' },
  outlook: { label: 'Outlook', logo: 'outlook' },
  imap: { label: 'IMAP', logo: 'imap' },
};

export function EmailProviderBadge({ provider }: { provider?: string }) {
  const key = (provider ?? 'gmail').trim().toLowerCase();
  const meta = PROVIDER_META[key] ?? { label: provider ? provider : 'Gmail', logo: key || 'gmail' };

  return (
    <span
      className="inline-flex shrink-0 items-center gap-1.5 rounded-full border border-border px-2.5 py-0.5 text-xs font-semibold text-ink"
      style={{ background: 'var(--color-surface-muted)' }}
    >
      <BrandLogo name={meta.logo} size={13} />
      <span>{meta.label}</span>
    </span>
  );
}
