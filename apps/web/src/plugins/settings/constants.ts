export const SECTIONS = [
  { id: 'profile', label: 'Profile' },
  { id: 'automation', label: 'Automation' },
  { id: 'sources', label: 'Job Boards' },
  { id: 'email', label: 'Email' },
  { id: 'providers', label: 'AI & Tools' },
  { id: 'channels', label: 'Messaging' },
  { id: 'mobile', label: 'Mobile Access' },
  { id: 'appearance', label: 'Appearance' },
  { id: 'privacy', label: 'Privacy' },
  { id: 'sign-in', label: 'Sign-in' },
  { id: 'system', label: 'System' },
] as const;
export type SectionId = (typeof SECTIONS)[number]['id'];

export const PLUGINS = [
  { id: 'jobs', name: 'Jobs', desc: 'Job feed, duplicates and job quality' },
  { id: 'resume', name: 'Resume & cover letters', desc: 'Master resume, tailoring, ATS checker' },
  { id: 'applications', name: 'Applications', desc: 'Pipeline, follow-ups and offer comparison' },
  { id: 'interview', name: 'Interview prep', desc: 'Prep packs, calendar, voice practice interviews' },
  { id: 'skills', name: 'Skills & learning paths', desc: 'Gap analysis, market demand, courses' },
  { id: 'agent', name: 'Assistant', desc: 'In-app assistant and Browser Automation' },
  { id: 'channels', name: 'Channels', desc: 'Telegram & WhatsApp approval cards and remote decisions' },
];

// Model suggestions per provider (suggestions only — any model name can be typed).
export const MODEL_SUGGESTIONS: Record<string, string[]> = {
  openai: ['gpt-4o', 'gpt-4o-mini', 'o3-mini'],
  anthropic: ['claude-sonnet-4-5', 'claude-haiku-4-5', 'claude-opus-4-1'],
  'google-gemini': ['gemini-2.5-pro', 'gemini-2.5-flash'],
  meta: ['llama-4-maverick', 'llama-3.3-70b'],
  mistral: ['mistral-large', 'mistral-small'],
  cohere: ['command-r-plus', 'command-r'],
  xai: ['grok-4', 'grok-3-mini'],
  deepseek: ['deepseek-chat', 'deepseek-reasoner'],
  ollama: ['llama3.1', 'mistral', 'qwen2.5'],
  together: ['meta-llama/Llama-3.3-70B-Instruct-Turbo', 'mistralai/Mixtral-8x7B-Instruct-v0.1'],
  groq: ['llama-3.3-70b-versatile', 'mixtral-8x7b-32768'],
  openrouter: ['openai/gpt-4o', 'anthropic/claude-sonnet-4.5'],
};

export const VAULT_NOTE = 'API keys are stored in the secure vault and never shown in the app.';
