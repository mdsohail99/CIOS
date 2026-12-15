import { describe, it, expect, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { PaletteSelector, PALETTES } from './palette-selector';
import { useAppStore } from '../store/app-store';

describe('PaletteSelector', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute('data-palette');
    document.documentElement.removeAttribute('data-theme');
    document.documentElement.classList.remove('theme-dark');
    // Theme 'light' (not 'system'): jsdom has no window.matchMedia, and
    // applyTheme() only touches it for the 'system' choice. Real browsers
    // always have matchMedia; the system path is covered by the selector's
    // dataset.theme fallback, not by clicking here.
    useAppStore.setState({ palette: 'nordic-slate', theme: 'light' });
  });

  it('renders all four palettes with labels, and Cobalt Orange marked Default', () => {
    render(<PaletteSelector />);
    expect(screen.getByRole('radiogroup', { name: 'Colour palette' })).toBeInTheDocument();
    for (const p of PALETTES) {
      expect(screen.getByRole('radio', { name: new RegExp(p.label) })).toBeInTheDocument();
    }
    expect(screen.getByText('Nordic Slate')).toBeInTheDocument();
    expect(screen.getByText('Blue Slate')).toBeInTheDocument();
    expect(screen.getByText('Cobalt Orange')).toBeInTheDocument();
    expect(screen.getByText('Classic')).toBeInTheDocument();
    expect(screen.getByText('Default')).toBeInTheDocument();
  });

  it('marks the active palette as checked and the others as unchecked', () => {
    useAppStore.setState({ palette: 'classic' });
    render(<PaletteSelector />);
    expect(screen.getByRole('radio', { name: /Classic/ })).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByRole('radio', { name: /Nordic Slate/ })).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByRole('radio', { name: /Blue Slate/ })).toHaveAttribute('aria-checked', 'false');
    expect(screen.getByRole('radio', { name: /Cobalt Orange/ })).toHaveAttribute('aria-checked', 'false');
  });

  it('clicking a palette applies it instantly: store, localStorage and data-palette', () => {
    render(<PaletteSelector />);
    fireEvent.click(screen.getByRole('radio', { name: /Cobalt Orange/ }));
    expect(useAppStore.getState().palette).toBe('cobalt-orange');
    expect(localStorage.getItem('cios-palette')).toBe('cobalt-orange');
    expect(document.documentElement.dataset.palette).toBe('cobalt-orange');
    expect(screen.getByRole('radio', { name: /Cobalt Orange/ })).toHaveAttribute('aria-checked', 'true');
    expect(screen.getByRole('radio', { name: /Nordic Slate/ })).toHaveAttribute('aria-checked', 'false');
  });

  it('renders each preview in its own palette tokens via data-palette attributes', () => {
    const { container } = render(<PaletteSelector />);
    for (const p of PALETTES) {
      const preview = container.querySelector(`[data-palette="${p.id}"][data-theme]`);
      expect(preview).not.toBeNull();
    }
  });

  it('shows no fake match percentage and renders dashboard mockup previews with accent chips', () => {
    const { container } = render(<PaletteSelector />);
    expect(screen.queryByText(/Match \d+%/)).toBeNull();
    expect(screen.queryByText('Match 92%')).toBeNull();
    expect(container.querySelectorAll('[data-palette-mockup]')).toHaveLength(PALETTES.length);
    expect(container.querySelectorAll('[data-palette-accent-chip]')).toHaveLength(PALETTES.length);
  });

  it('compact variant renders four swatch buttons that switch the palette', () => {
    render(<PaletteSelector compact />);
    expect(screen.getByRole('radio', { name: 'Cobalt Orange palette (Default)' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Nordic Slate palette' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Blue Slate palette' })).toBeInTheDocument();
    expect(screen.getByRole('radio', { name: 'Classic palette' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('radio', { name: 'Cobalt Orange palette (Default)' }));
    expect(useAppStore.getState().palette).toBe('cobalt-orange');
    expect(localStorage.getItem('cios-palette')).toBe('cobalt-orange');
    expect(document.documentElement.dataset.palette).toBe('cobalt-orange');
  });
});
