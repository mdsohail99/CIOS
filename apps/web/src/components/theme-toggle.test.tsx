import { describe, it, expect, beforeEach } from 'vitest';
import { render, screen, fireEvent } from '@testing-library/react';
import { ThemeToggle } from './theme-toggle';
import { useAppStore } from '../store/app-store';
describe('ThemeToggle', () => {
  beforeEach(() => {
    localStorage.clear();
    document.documentElement.removeAttribute('data-palette');
    document.documentElement.removeAttribute('data-theme');
    document.documentElement.classList.remove('theme-dark');
    useAppStore.setState({ palette: 'blue-slate', theme: 'light' });
  });

  it('offers light, dark and system options', () => {
    render(<ThemeToggle />);
    expect(screen.getByRole('button', { name: 'Light' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Dark' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'System' })).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Dark' }));
    expect(document.documentElement.classList.contains('theme-dark')).toBe(true);
  });

  it('switching appearance does not change the palette (store, localStorage, data-palette)', () => {
    // Start on Cobalt Orange, light mode.
    localStorage.setItem('cios-palette', 'cobalt-orange');
    useAppStore.setState({ palette: 'cobalt-orange', theme: 'light' });
    render(<ThemeToggle />);
    fireEvent.click(screen.getByRole('button', { name: 'Dark' }));
    expect(document.documentElement.dataset.theme).toBe('dark');
    expect(document.documentElement.classList.contains('theme-dark')).toBe(true);
    expect(document.documentElement.dataset.palette).toBe('cobalt-orange');
    expect(localStorage.getItem('cios-palette')).toBe('cobalt-orange');
    expect(useAppStore.getState().palette).toBe('cobalt-orange');
    expect(useAppStore.getState().theme).toBe('dark');
    // And back: appearance flips, palette still untouched.
    fireEvent.click(screen.getByRole('button', { name: 'Light' }));
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(document.documentElement.dataset.palette).toBe('cobalt-orange');
    expect(localStorage.getItem('cios-palette')).toBe('cobalt-orange');
  });

  it('switching appearance keeps Classic (existing-user palette) intact', () => {
    localStorage.setItem('cios-palette', 'classic');
    useAppStore.setState({ palette: 'classic', theme: 'dark' });
    render(<ThemeToggle />);
    fireEvent.click(screen.getByRole('button', { name: 'Light' }));
    expect(document.documentElement.dataset.palette).toBe('classic');
    expect(localStorage.getItem('cios-palette')).toBe('classic');
    expect(document.documentElement.dataset.theme).toBe('light');
    expect(document.documentElement.classList.contains('theme-dark')).toBe(false);
  });

  it('the pressed appearance option matches the store theme', () => {
    useAppStore.setState({ theme: 'dark' });
    render(<ThemeToggle />);
    expect(screen.getByRole('button', { name: 'Dark' })).toHaveAttribute('aria-pressed', 'true');
    expect(screen.getByRole('button', { name: 'Light' })).toHaveAttribute('aria-pressed', 'false');
    expect(screen.getByRole('button', { name: 'System' })).toHaveAttribute('aria-pressed', 'false');
  });
});
