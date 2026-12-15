import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { UpdateModal } from './update-modal';
import { AppShell } from './app-shell';
import { resetDesktopUpdateCache } from '../lib/desktop-updater';
import { useAppStore } from '../store/app-store';

vi.mock('../lib/api', () => ({
  api: {
    listPlugins: vi.fn().mockResolvedValue([
      { pluginId: 'dashboard', enabled: true },
      { pluginId: 'settings', enabled: true },
      { pluginId: 'activity', enabled: true },
    ]),
    listProfiles: vi.fn().mockResolvedValue([]),
    revokeRefreshToken: vi.fn(),
    getMe: vi.fn(),
  },
}));

describe('Desktop auto-updater UI & startup check', () => {
  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem('cios-install-token', 'test-install-token');
    useAppStore.setState({ agentOpen: false, settings: null, theme: 'light', palette: 'nordic-slate' });
    resetDesktopUpdateCache();
  });

  afterEach(() => {
    delete (window as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__;
    resetDesktopUpdateCache();
  });

  it('checks for updates, shows release notes, and invokes install_update on confirmation', async () => {
    const invoke = vi.fn(async (cmd: string) => {
      if (cmd === 'check_for_update') {
        return {
          kind: 'available',
          version: '1.0.1',
          currentVersion: '1.0.0',
          body: 'Fixes auto-port fallback and speeds up startup.',
        };
      }
      if (cmd === 'install_update') {
        return 'ok';
      }
      return null;
    });
    (window as unknown as { __TAURI_INTERNALS__: { invoke: typeof invoke } }).__TAURI_INTERNALS__ = { invoke };

    render(<UpdateModal open onClose={() => {}} currentVersion="1.0.0" />);

    fireEvent.click(screen.getByRole('button', { name: 'Check for updates' }));

    expect(await screen.findByText('CIOS v1.0.1 is available to install.')).toBeTruthy();
    expect(screen.getByText('Fixes auto-port fallback and speeds up startup.')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: 'Install v1.0.1 & Restart' }));
    await waitFor(() => {
      expect(invoke).toHaveBeenCalledWith('install_update');
    });
  });

  it('surfaces install errors honestly and keeps retry available', async () => {
    const invoke = vi.fn(async (cmd: string) => {
      if (cmd === 'install_update') {
        throw new Error('signature verification failed');
      }
      return null;
    });
    (window as unknown as { __TAURI_INTERNALS__: { invoke: typeof invoke } }).__TAURI_INTERNALS__ = { invoke };

    render(
      <UpdateModal
        open
        onClose={() => {}}
        currentVersion="1.0.0"
        initialAvailable={{ version: '1.0.1', currentVersion: '1.0.0', body: null }}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Install v1.0.1 & Restart' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('signature verification failed');
    expect(screen.getByRole('button', { name: 'Install v1.0.1 & Restart' })).toBeTruthy();
  });

  it('runs startup check on desktop launch, renders header badge, and opens UpdateModal when clicked', async () => {
    const invoke = vi.fn(async (cmd: string) => {
      if (cmd === 'check_for_update') {
        return {
          kind: 'available',
          version: '1.0.1',
          currentVersion: '1.0.0',
          body: 'New release notes.',
        };
      }
      return null;
    });
    (window as unknown as { __TAURI_INTERNALS__: { invoke: typeof invoke } }).__TAURI_INTERNALS__ = { invoke };

    render(
      <MemoryRouter>
        <AppShell />
      </MemoryRouter>,
    );

    const badges = await screen.findAllByRole('button', { name: 'CIOS v1.0.1 update available. Open software updates.' });
    expect(badges.length).toBe(2);
    expect(badges[0].textContent).toContain('Update v1.0.1');

    fireEvent.click(badges[0]);
    expect(await screen.findByRole('dialog')).toBeTruthy();
    expect(screen.getByText('CIOS v1.0.1 is available to install.')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Install v1.0.1 & Restart' })).toBeTruthy();
  });
});
