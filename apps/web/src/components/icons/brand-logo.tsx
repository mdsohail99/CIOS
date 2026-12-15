// Tier 2 offline brand & AI provider logos — bundled at build time via Vite
// raw imports so zero external CDN requests exist in production builds.
// Monochrome logos use `currentColor` and inherit `text-ink` cleanly in
// both Light and Dark themes.
const logoModules = import.meta.glob<string>('../../assets/logos/**/*.svg', {
  query: '?raw',
  import: 'default',
  eager: true,
});

const LOGO_MAP: Record<string, string> = {};
for (const [path, raw] of Object.entries(logoModules)) {
  const normalized = path.replace(/\\/g, '/');
  const match = normalized.match(/assets\/logos\/(.+)\.svg$/);
  if (match) {
    const key = match[1]; // e.g. "gmail", "linkedin", "models/openai"
    LOGO_MAP[key] = raw;
    const base = key.split('/').pop();
    if (base && !(base in LOGO_MAP)) {
      LOGO_MAP[base] = raw;
    }
  }
}

const PROVIDER_ALIASES: Record<string, string> = {
  'google-gemini': 'models/google',
  gemini: 'models/google',
  claude: 'models/anthropic',
  anthropic: 'models/anthropic',
  openai: 'models/openai',
  meta: 'models/meta',
  mistral: 'models/mistral',
  xai: 'models/xai',
  deepseek: 'models/deepseek',
  together: 'models/together',
  groq: 'models/groq',
  openrouter: 'models/openrouter',
  huggingface: 'models/huggingface',
  nvidia: 'models/nvidia',
  azure: 'models/azure',
  bedrock: 'models/amazon-bedrock',
  'amazon-bedrock': 'models/amazon-bedrock',
  'google-vertex': 'models/google-vertex',
  qwen: 'models/qwen',
  kimi: 'models/kimi',
  moonshot: 'models/moonshot',
  minimax: 'models/minimax',
  fireworks: 'models/fireworks',
  cerebras: 'models/cerebras',
  cloudflare: 'models/cloudflare',
  vercel: 'models/vercel',
  'google-calendar': 'googlecalendar',
  'google-docs': 'googledocs',
  'google-drive': 'googledrive',
  'google-sheets': 'googlesheets',
  'openai-compatible': 'server',
  ollama: 'server',
  'lm-studio': 'server',
  cohere: 'server',
  imap: 'server',
};

export function resolveBrandLogoSvg(name: string): string {
  const key = name.trim().toLowerCase();
  const mapped = PROVIDER_ALIASES[key] ?? key;
  return LOGO_MAP[mapped] ?? LOGO_MAP[`models/${mapped}`] ?? LOGO_MAP.server ?? '';
}

export interface BrandLogoProps {
  name: string;
  size?: number;
  className?: string;
}

export function BrandLogo({ name, size = 18, className = '' }: BrandLogoProps) {
  const svg = resolveBrandLogoSvg(name);
  return (
    <span
      aria-hidden="true"
      data-brand-logo={name}
      className={`ico-pop inline-flex shrink-0 items-center justify-center text-ink [&>svg]:h-full [&>svg]:w-full ${className}`.trim()}
      style={{ width: size, height: size }}
      dangerouslySetInnerHTML={{ __html: svg }}
    />
  );
}
