import { describe, it, expect, afterEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import { BackendOffline } from './empty-state';

type Runtime = { __CIOS_RUNTIME__?: { backendDetail?: string } };

afterEach(() => {
  delete (globalThis as Runtime).__CIOS_RUNTIME__;
});

describe('BackendOffline', () => {
  it('falls back to generic advice in a browser', () => {
    render(<BackendOffline />);
    expect(screen.getByText(/Start the backend/)).toBeInTheDocument();
  });

  it('shows the desktop shell diagnosis when it published one', () => {
    (globalThis as Runtime).__CIOS_RUNTIME__ = {
      backendDetail: 'port 8000 is already in use by a process that is not a CIOS API',
    };
    render(<BackendOffline />);
    expect(screen.getByText(/port 8000 is already in use/)).toBeInTheDocument();
    expect(screen.queryByText(/Start the backend/)).not.toBeInTheDocument();
  });
});
