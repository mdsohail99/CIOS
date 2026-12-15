import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { ChatMarkdown } from './chat-markdown';

describe('ChatMarkdown', () => {
  it('renders headings, bold text, numbered lists, bullet lists, and inline code without raw markdown markers', () => {
    const md = [
      '### Suggested Next Steps:',
      '1. Review **Software Engineer** at `Acme`',
      '2. Tailor your *master* resume',
      '',
      '- Remote friendly',
    ].join('\n');
    const { container } = render(<ChatMarkdown text={md} />);
    expect(screen.getByText('Suggested Next Steps:')).toBeTruthy();
    expect(container.querySelector('strong')?.textContent).toBe('Software Engineer');
    expect(container.querySelector('code')?.textContent).toBe('Acme');
    expect(container.querySelector('em')?.textContent).toBe('master');
    expect(container.querySelectorAll('ol li')).toHaveLength(2);
    expect(container.querySelectorAll('ul li')).toHaveLength(1);
    expect(container.textContent).not.toContain('**');
    expect(container.textContent).not.toContain('###');
  });

  it('renders GFM tables, horizontal rules, blockquotes, safe links, and keeps snake_case intact', () => {
    const md = [
      '| # | Role | Match |',
      '|---|------|------:|',
      '| 1 | **Backend Engineer** | 81% |',
      '',
      '---',
      '',
      '> Note for search_jobs_tool check',
      '',
      'Open [Jobs page](/jobs) or [Bad link](javascript:alert(1)).',
    ].join('\n');
    const { container } = render(<ChatMarkdown text={md} />);
    expect(container.querySelector('table')).toBeTruthy();
    expect(container.querySelectorAll('thead th')).toHaveLength(3);
    expect(container.querySelectorAll('tbody tr')).toHaveLength(1);
    expect(container.querySelector('hr')).toBeTruthy();
    expect(container.querySelector('blockquote')?.textContent).toContain('search_jobs_tool');
    const links = Array.from(container.querySelectorAll('a'));
    expect(links).toHaveLength(1);
    expect(links[0].getAttribute('href')).toBe('/jobs');
    expect(container.textContent).toContain('Bad link');
    expect(container.textContent).not.toContain('javascript:');
    expect(container.textContent).not.toContain('|---|');
  });

  it('autolinks bare URLs, preserves contrast in user bubbles, and adds Copy button to fenced code blocks', () => {
    const md = [
      'Visit https://example.com/jobs. Check `npm test`',
      '',
      '```ts',
      'const x = 42;',
      '```',
    ].join('\n');
    const { container } = render(<ChatMarkdown text={md} variant="user" />);
    const link = container.querySelector('a');
    expect(link?.getAttribute('href')).toBe('https://example.com/jobs');
    expect(link?.style.color).toBe('inherit');
    const inlineCode = container.querySelector('p code');
    expect(inlineCode?.getAttribute('style')).toContain('color: inherit');
    expect(screen.getByText('ts')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Copy' })).toBeTruthy();
  });
});
