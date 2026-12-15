import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';
import { BrowserViewport, mapClientCoordsToViewport, normalizeFrameDataUri } from './browser-viewport';
import type { BrowserSession } from '../../../lib/types';

vi.mock('../../../lib/api', () => ({
  api: {
    getBrowserWsUrl: (runId: string) => `ws://localhost/api/v1/agent/browser/${runId}/stream`,
  },
}));

class MockWebSocket {
  static OPEN = 1;
  static CLOSED = 3;
  static instances: MockWebSocket[] = [];

  url: string;
  readyState = MockWebSocket.OPEN;
  sent: string[] = [];
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;
  close = vi.fn(() => {
    this.readyState = MockWebSocket.CLOSED;
  });

  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
  }

  send(data: string) {
    this.sent.push(data);
  }

  emitOpen() {
    this.onopen?.(new Event('open'));
  }

  emitMessage(payload: unknown) {
    this.onmessage?.(new MessageEvent('message', { data: JSON.stringify(payload) }));
  }
}

const BASE_SESSION: BrowserSession = {
  runId: 'run-vp-1',
  userId: 'u1',
  jobId: 'job-1',
  jobTitle: 'Backend Engineer',
  applicationId: 'app-1',
  status: 'user-control',
  control: 'user',
  paused: false,
  currentUrl: 'https://example.com/apply',
  live: true,
  liveError: null,
  dryRun: true,
  steps: [],
  latestScreenshotId: null,
  latestScreenshot: null,
  screenshotCount: 0,
  canGoBack: true,
  canGoForward: false,
  viewportWidth: 1280,
  viewportHeight: 800,
};

describe('BrowserViewport helpers', () => {
  it('normalizes raw base64 frames and preserves data URIs', () => {
    expect(normalizeFrameDataUri('AQID', 'image/jpeg')).toBe('data:image/jpeg;base64,AQID');
    expect(normalizeFrameDataUri('data:image/png;base64,iVBOR', 'image/jpeg')).toBe('data:image/png;base64,iVBOR');
  });

  it('maps client pointer coordinates proportionally into remote viewport dimensions', () => {
    expect(
      mapClientCoordsToViewport(250, 200, { left: 50, top: 100, width: 640, height: 400 }, 1280, 800),
    ).toEqual({ x: 400, y: 200 });
    expect(
      mapClientCoordsToViewport(0, 0, { left: 50, top: 100, width: 640, height: 400 }, 1280, 800),
    ).toEqual({ x: 0, y: 0 });
  });
});

describe('BrowserViewport component', () => {
  const originalWebSocket = globalThis.WebSocket;
  const originalImage = globalThis.Image;
  const drawImageSpy = vi.fn();
  const originalGetContext = HTMLCanvasElement.prototype.getContext;

  beforeEach(() => {
    vi.clearAllMocks();
    MockWebSocket.instances = [];
    globalThis.WebSocket = MockWebSocket as unknown as typeof WebSocket;
    HTMLCanvasElement.prototype.getContext = vi.fn(() => ({ drawImage: drawImageSpy })) as unknown as typeof HTMLCanvasElement.prototype.getContext;
    globalThis.Image = class {
      onload: (() => void) | null = null;
      set src(_value: string) {
        this.onload?.();
      }
    } as unknown as typeof Image;
  });

  afterEach(() => {
    globalThis.WebSocket = originalWebSocket;
    globalThis.Image = originalImage;
    HTMLCanvasElement.prototype.getContext = originalGetContext;
  });

  it('connects WebSocket, draws incoming frames onto <canvas>, and updates status pill', () => {
    const onSessionUpdate = vi.fn();
    const { container } = render(<BrowserViewport session={BASE_SESSION} onSessionUpdate={onSessionUpdate} />);

    expect(MockWebSocket.instances).toHaveLength(1);
    const ws = MockWebSocket.instances[0];
    expect(ws.url).toBe('ws://localhost/api/v1/agent/browser/run-vp-1/stream');
    expect(screen.getByTestId('viewport-connection-status')).toHaveTextContent('Connecting…');

    act(() => {
      ws.emitOpen();
      ws.emitMessage({
        type: 'frame',
        data: 'AQIDBA==',
        mime: 'image/jpeg',
        width: 1440,
        height: 900,
        seq: 1,
      });
      ws.emitMessage({
        type: 'session',
        session: { ...BASE_SESSION, currentUrl: 'https://example.com/step-2' },
      });
    });

    expect(screen.getByTestId('viewport-connection-status')).toHaveTextContent('Live stream');
    const canvas = screen.getByRole('application', { name: 'Interactive Browser Viewport' }) as HTMLCanvasElement;
    expect(canvas.width).toBe(1440);
    expect(canvas.height).toBe(900);
    expect(drawImageSpy).toHaveBeenCalledTimes(1);
    expect(onSessionUpdate).toHaveBeenCalledWith(expect.objectContaining({ currentUrl: 'https://example.com/step-2' }));

    expect(container.textContent).not.toContain('LiveCanvas');
    expect(container.textContent).not.toContain('Console');
  });

  it('dispatches mouse, wheel, keyboard, and paste events over WebSocket when control is user', () => {
    render(<BrowserViewport session={BASE_SESSION} />);
    const ws = MockWebSocket.instances[0];
    act(() => ws.emitOpen());

    const canvas = screen.getByRole('application', { name: 'Interactive Browser Viewport' });
    vi.spyOn(canvas, 'getBoundingClientRect').mockReturnValue({
      left: 100,
      top: 50,
      width: 640,
      height: 400,
      right: 740,
      bottom: 450,
      x: 100,
      y: 50,
      toJSON: () => ({}),
    });

    fireEvent.mouseDown(canvas, { clientX: 420, clientY: 250, button: 0, detail: 1 });
    fireEvent.mouseUp(canvas, { clientX: 420, clientY: 250, button: 0 });
    fireEvent.wheel(canvas, { clientX: 420, clientY: 250, deltaX: 0, deltaY: 120 });
    fireEvent.keyDown(canvas, { key: 'a', code: 'KeyA' });
    fireEvent.keyUp(canvas, { key: 'a', code: 'KeyA' });
    fireEvent.paste(canvas, {
      clipboardData: { getData: () => '998877' },
    });

    const parsed = ws.sent.map((raw) => JSON.parse(raw) as Record<string, unknown>);
    expect(parsed).toEqual(
      expect.arrayContaining([
        expect.objectContaining({ type: 'mouse', action: 'down', x: 640, y: 400, button: 'left' }),
        expect.objectContaining({ type: 'mouse', action: 'up', x: 640, y: 400, button: 'left' }),
        expect.objectContaining({ type: 'mouse', action: 'wheel', x: 640, y: 400, deltaY: 120 }),
        expect.objectContaining({ type: 'key', action: 'down', key: 'a', code: 'KeyA', text: 'a' }),
        expect.objectContaining({ type: 'key', action: 'up', key: 'a', code: 'KeyA' }),
        expect.objectContaining({ type: 'paste', text: '998877' }),
      ]),
    );
  });

  it('blocks interactive WS events and prompts Take over when control is agent', () => {
    const onTakeOver = vi.fn();
    render(<BrowserViewport session={{ ...BASE_SESSION, control: 'agent' }} onTakeOver={onTakeOver} />);
    const ws = MockWebSocket.instances[0];
    act(() => ws.emitOpen());

    const canvas = screen.getByRole('application', { name: 'Interactive Browser Viewport' });
    fireEvent.mouseDown(canvas, { clientX: 100, clientY: 100 });
    fireEvent.keyDown(canvas, { key: 'Enter', code: 'Enter' });
    expect(ws.sent).toHaveLength(0);

    expect(screen.getByRole('button', { name: 'Back' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Forward' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Reload' })).toBeDisabled();

    fireEvent.click(screen.getByRole('button', { name: 'Take over' }));
    expect(onTakeOver).toHaveBeenCalledTimes(1);
    expect(screen.getByText((_, node) => node?.textContent === 'Click Take over to interact directly')).toBeTruthy();
  });

  it('auto-focuses <canvas> when control transitions to user', () => {
    const { rerender } = render(<BrowserViewport session={{ ...BASE_SESSION, control: 'agent' }} />);
    const canvas = screen.getByRole('application', { name: 'Interactive Browser Viewport' });
    expect(document.activeElement).not.toBe(canvas);

    rerender(<BrowserViewport session={{ ...BASE_SESSION, control: 'user' }} />);
    expect(document.activeElement).toBe(canvas);
  });

  it('wires Back, Forward, Reload, and Enter-in-URL-bar navigation', () => {
    const onBack = vi.fn();
    const onForward = vi.fn();
    const onReload = vi.fn();
    const onNavigateUrl = vi.fn();

    render(
      <BrowserViewport
        session={{ ...BASE_SESSION, canGoBack: true, canGoForward: true }}
        onBack={onBack}
        onForward={onForward}
        onReload={onReload}
        onNavigateUrl={onNavigateUrl}
      />,
    );

    fireEvent.click(screen.getByRole('button', { name: 'Back' }));
    expect(onBack).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Forward' }));
    expect(onForward).toHaveBeenCalledTimes(1);
    fireEvent.click(screen.getByRole('button', { name: 'Reload' }));
    expect(onReload).toHaveBeenCalledTimes(1);

    const urlInput = screen.getByLabelText('Page address') as HTMLInputElement;
    fireEvent.focus(urlInput);
    fireEvent.change(urlInput, { target: { value: 'https://example.com/verify' } });
    fireEvent.keyDown(urlInput, { key: 'Enter' });
    expect(onNavigateUrl).toHaveBeenCalledWith('https://example.com/verify');
  });
});
