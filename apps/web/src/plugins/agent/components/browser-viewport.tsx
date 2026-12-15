import { useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import { api } from '../../../lib/api';
import type { BrowserSession } from '../../../lib/types';

export interface BrowserViewportProps {
  session: BrowserSession;
  onSessionUpdate?: (s: BrowserSession) => void;
  onNavigateUrl?: (url: string) => void;
  onBack?: () => void;
  onForward?: () => void;
  onReload?: () => void;
  onTakeOver?: () => void;
  compact?: boolean;
  onExpand?: () => void;
  streamEnabled?: boolean;
}

type WsState = 'connecting' | 'live' | 'standby' | 'error';

export function normalizeFrameDataUri(data: string, mime: 'image/jpeg' | 'image/png' | string = 'image/jpeg'): string {
  if (data.startsWith('data:')) return data;
  return `data:${mime};base64,${data}`;
}

export function mapClientCoordsToViewport(
  clientX: number,
  clientY: number,
  rect: { left: number; top: number; width: number; height: number },
  vpWidth: number,
  vpHeight: number,
): { x: number; y: number } {
  const safeW = rect.width > 0 ? rect.width : vpWidth;
  const safeH = rect.height > 0 ? rect.height : vpHeight;
  const x = Math.round(Math.max(0, Math.min(vpWidth, ((clientX - rect.left) / safeW) * vpWidth)));
  const y = Math.round(Math.max(0, Math.min(vpHeight, ((clientY - rect.top) / safeH) * vpHeight)));
  return { x, y };
}

function mouseButtonName(button: number): 'left' | 'middle' | 'right' {
  if (button === 1) return 'middle';
  if (button === 2) return 'right';
  return 'left';
}

function modifierMask(e: { altKey: boolean; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean }): number {
  let mask = 0;
  if (e.altKey) mask |= 1;
  if (e.ctrlKey) mask |= 2;
  if (e.metaKey) mask |= 4;
  if (e.shiftKey) mask |= 8;
  return mask;
}

function drawUriOnCanvas(canvas: HTMLCanvasElement | null, dataUri: string) {
  if (!canvas || !dataUri || typeof Image === 'undefined') return;
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  const img = new Image();
  img.onload = () => {
    const context = canvas.getContext('2d');
    if (context) {
      context.drawImage(img, 0, 0, canvas.width, canvas.height);
    }
  };
  img.src = dataUri;
}

export function BrowserViewport({
  session,
  onSessionUpdate,
  onNavigateUrl,
  onBack,
  onForward,
  onReload,
  onTakeOver,
  compact = false,
  onExpand,
  streamEnabled = true,
}: BrowserViewportProps) {
  const { t } = useTranslation();
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const lastMoveAtRef = useRef(0);
  const onSessionUpdateRef = useRef(onSessionUpdate);
  useEffect(() => {
    onSessionUpdateRef.current = onSessionUpdate;
  }, [onSessionUpdate]);

  const [urlDraft, setUrlDraft] = useState<string | null>(null);
  const [isEditingUrl, setIsEditingUrl] = useState(false);
  const [wsTrack, setWsTrack] = useState<{ runId: string; state: WsState; error?: string } | null>(null);
  const [frameState, setFrameState] = useState<{ runId: string; width: number; height: number; hasFrame: boolean } | null>(null);

  const defaultW = session.viewportWidth && session.viewportWidth > 0 ? session.viewportWidth : 1280;
  const defaultH = session.viewportHeight && session.viewportHeight > 0 ? session.viewportHeight : 800;
  const canvasW = frameState?.runId === session.runId && frameState.width > 0 ? frameState.width : defaultW;
  const canvasH = frameState?.runId === session.runId && frameState.height > 0 ? frameState.height : defaultH;
  const hasStreamFrame = frameState?.runId === session.runId && frameState.hasFrame;
  const hasVisualFrame = Boolean(session.latestScreenshot) || hasStreamFrame;

  const isUser = session.control === 'user';
  const displayedUrl = isEditingUrl && urlDraft !== null ? urlDraft : (session.currentUrl || '');

  // Paint fallback/initial screenshot onto the canvas whenever available.
  useEffect(() => {
    if (session.latestScreenshot) {
      drawUriOnCanvas(canvasRef.current, session.latestScreenshot);
    }
  }, [session.latestScreenshot, canvasW, canvasH]);

  // Auto-focus canvas when direct interactive user control begins.
  useEffect(() => {
    if (!compact && session.control === 'user') {
      canvasRef.current?.focus();
    }
  }, [compact, session.control]);

  // Connect live WebSocket frame + input bridge when session is live.
  useEffect(() => {
    if (!session.live || !streamEnabled || typeof WebSocket === 'undefined' || typeof api.getBrowserWsUrl !== 'function') {
      return undefined;
    }
    const runId = session.runId;
    const protocols = typeof api.getBrowserWsProtocols === 'function' ? api.getBrowserWsProtocols() : undefined;
    const ws = protocols?.length
      ? new WebSocket(api.getBrowserWsUrl(runId), protocols)
      : new WebSocket(api.getBrowserWsUrl(runId));
    wsRef.current = ws;

    ws.onopen = () => {
      setWsTrack({ runId, state: 'live' });
    };

    ws.onmessage = (ev: MessageEvent) => {
      if (typeof ev.data !== 'string') return;
      let msg: Record<string, unknown>;
      try {
        msg = JSON.parse(ev.data) as Record<string, unknown>;
      } catch {
        return;
      }
      if (msg.type === 'session' && msg.session && typeof msg.session === 'object') {
        onSessionUpdateRef.current?.(msg.session as BrowserSession);
      } else if (msg.type === 'frame' && typeof msg.data === 'string') {
        const mime = typeof msg.mime === 'string' ? msg.mime : 'image/jpeg';
        const nextW = typeof msg.width === 'number' && msg.width > 0 ? msg.width : defaultW;
        const nextH = typeof msg.height === 'number' && msg.height > 0 ? msg.height : defaultH;
        setWsTrack({ runId, state: 'live' });
        setFrameState({ runId, width: nextW, height: nextH, hasFrame: true });
        drawUriOnCanvas(canvasRef.current, normalizeFrameDataUri(msg.data, mime));
      } else if (msg.type === 'error') {
        setWsTrack({
          runId,
          state: 'error',
          error: typeof msg.message === 'string' ? msg.message : 'Viewport stream error.',
        });
      }
    };

    ws.onerror = () => {
      setWsTrack({ runId, state: 'error', error: 'Viewport stream connection interrupted.' });
    };

    ws.onclose = () => {
      if (wsRef.current === ws) {
        wsRef.current = null;
      }
      setWsTrack((prev) => (prev && prev.runId === runId && prev.state === 'error' ? prev : { runId, state: 'standby' }));
    };

    return () => {
      if (wsRef.current === ws) {
        wsRef.current = null;
      }
      ws.close();
    };
  }, [session.live, session.runId, streamEnabled, defaultW, defaultH]);

  function sendWs(payload: Record<string, unknown>) {
    const ws = wsRef.current;
    if (!isUser || !ws) return;
    if (typeof WebSocket !== 'undefined' && ws.readyState !== undefined && ws.readyState !== WebSocket.OPEN) {
      return;
    }
    ws.send(JSON.stringify(payload));
  }

  function handleToolbar(action: 'back' | 'forward' | 'reload' | 'navigate', targetUrl?: string) {
    if (!isUser) return;
    if (action === 'back') {
      if (onBack) onBack();
      else sendWs({ type: 'toolbar', action: 'back' });
      return;
    }
    if (action === 'forward') {
      if (onForward) onForward();
      else sendWs({ type: 'toolbar', action: 'forward' });
      return;
    }
    if (action === 'reload') {
      if (onReload) onReload();
      else sendWs({ type: 'toolbar', action: 'reload' });
      return;
    }
    const cleanUrl = (targetUrl ?? displayedUrl).trim();
    if (!cleanUrl) return;
    setIsEditingUrl(false);
    setUrlDraft(null);
    if (onNavigateUrl) onNavigateUrl(cleanUrl);
    else sendWs({ type: 'toolbar', action: 'navigate', url: cleanUrl });
  }

  function toViewportCoords(clientX: number, clientY: number) {
    const rect = canvasRef.current?.getBoundingClientRect() ?? { left: 0, top: 0, width: canvasW, height: canvasH };
    return mapClientCoordsToViewport(clientX, clientY, rect, canvasW, canvasH);
  }

  const effectiveWsState: WsState = !session.live
    ? 'standby'
    : wsTrack?.runId === session.runId
      ? wsTrack.state
      : 'connecting';

  const statusMeta: Record<WsState, { label: string; bg: string; fg: string }> = {
    live: { label: t('agent.viewport.ws.live'), bg: 'var(--color-success-bg)', fg: 'var(--color-success)' },
    connecting: { label: t('agent.viewport.ws.connecting'), bg: 'var(--color-primary-subtle)', fg: 'var(--color-primary)' },
    standby: { label: t('agent.viewport.ws.standby'), bg: 'var(--color-surface-muted)', fg: 'var(--color-muted)' },
    error: { label: t('agent.viewport.ws.error'), bg: 'var(--color-error-bg)', fg: 'var(--color-error)' },
  };
  const badge = statusMeta[effectiveWsState];

  if (compact) {
    return (
      <div className="mt-2 rounded border border-border overflow-hidden" data-testid="browser-viewport-compact">
        <button
          type="button"
          onClick={onExpand}
          aria-label={t('agent.viewport.openFullScreenAria')}
          className="block w-full text-start"
        >
          <div className="flex items-center justify-between border-b border-border px-2.5 py-1.5 text-[11px]" style={{ background: 'var(--color-surface-muted)' }}>
            <span className="font-semibold text-ink">{t('agent.viewport.title')}</span>
            <span className="rounded px-1.5 py-0.5 font-semibold" style={{ background: badge.bg, color: badge.fg }}>
              {badge.label}
            </span>
          </div>
          {hasVisualFrame ? (
            <canvas
              ref={canvasRef}
              width={canvasW}
              height={canvasH}
              aria-label={t('agent.viewport.previewAria', { url: session.currentUrl || t('agent.viewport.jobPageFallback') })}
              className="block w-full max-w-full h-auto"
              style={{ aspectRatio: `${canvasW} / ${canvasH}` }}
            />
          ) : (
            <p className="p-2.5 text-xs text-muted">
              {session.live ? t('agent.viewport.waitingFrames') : t('agent.viewport.standby')}
            </p>
          )}
        </button>
      </div>
    );
  }

  return (
    <section
      className="flex flex-col gap-2 min-w-0"
      aria-label={t('agent.viewport.title')}
      data-testid="browser-viewport"
    >
      <div
        className="flex flex-wrap items-center gap-2 rounded-lg border border-border p-2"
        style={{ background: 'var(--color-surface-muted)' }}
      >
        <div className="flex items-center gap-1.5">
          <button
            type="button"
            className="btn-secondary min-h-touch px-2.5 text-xs"
            aria-label={t('common.back')}
            disabled={!(isUser && session.canGoBack)}
            onClick={() => handleToolbar('back')}
          >
            {t('common.back')}
          </button>
          <button
            type="button"
            className="btn-secondary min-h-touch px-2.5 text-xs"
            aria-label={t('common.forward')}
            disabled={!(isUser && session.canGoForward)}
            onClick={() => handleToolbar('forward')}
          >
            {t('common.forward')}
          </button>
          <button
            type="button"
            className="btn-secondary min-h-touch px-2.5 text-xs"
            aria-label={t('common.reload')}
            disabled={!isUser}
            onClick={() => handleToolbar('reload')}
          >
            {t('common.reload')}
          </button>
        </div>

        <form
          className="flex flex-1 min-w-[160px] items-center gap-1.5"
          onSubmit={(e) => {
            e.preventDefault();
            handleToolbar('navigate', displayedUrl);
          }}
        >
          <label htmlFor="viewport-url" className="sr-only">{t('agent.viewport.pageAddressLabel')}</label>
          <input
            id="viewport-url"
            dir="ltr"
            type="url"
            className="input flex-1 min-w-0 min-h-touch text-xs"
            value={displayedUrl}
            readOnly={!isUser}
            placeholder="https://…"
            onFocus={() => {
              if (!isUser) return;
              setIsEditingUrl(true);
              setUrlDraft(session.currentUrl || '');
            }}
            onBlur={() => {
              setIsEditingUrl(false);
              setUrlDraft(null);
            }}
            onChange={(e) => {
              if (!isUser) return;
              setUrlDraft(e.target.value);
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && isUser) {
                e.preventDefault();
                handleToolbar('navigate', displayedUrl);
              }
            }}
          />
          {isUser && (
            <button type="submit" className="btn-secondary min-h-touch px-3 text-xs shrink-0">
              {t('common.go')}
            </button>
          )}
        </form>

        <span
          data-testid="viewport-connection-status"
          className="inline-flex items-center rounded border px-2.5 py-1 text-xs font-semibold shrink-0"
          style={{ background: badge.bg, color: badge.fg, borderColor: 'var(--color-border)' }}
        >
          {badge.label}
        </span>
      </div>

      {!isUser && (
        <div
          className="flex flex-wrap items-center justify-between gap-2 rounded border border-border px-3 py-2 text-xs"
          style={{ background: 'var(--color-surface-muted)' }}
        >
          <span className="text-muted">
            {t('agent.viewport.takeOverPromptBefore')} <strong className="text-ink">{t('agent.viewport.takeOverPromptStrong')}</strong> {t('agent.viewport.takeOverPromptAfter')}
          </span>
          {onTakeOver && (
            <button type="button" className="btn-secondary min-h-touch text-xs shrink-0" onClick={onTakeOver}>
              {t('agent.takeOver')}
            </button>
          )}
        </div>
      )}

      {wsTrack?.runId === session.runId && wsTrack.state === 'error' && wsTrack.error && (
        <p role="alert" className="text-xs font-semibold" style={{ color: 'var(--color-error)' }}>
          {wsTrack.error}
        </p>
      )}

      {!session.live && !hasVisualFrame ? (
        <div className="rounded-lg border border-border p-6 text-sm text-muted">
          {t('agent.viewport.failedToStart')}
        </div>
      ) : (
        <div className="relative w-full overflow-hidden rounded-lg border border-border" style={{ background: 'var(--color-surface-muted)' }}>
          {!hasVisualFrame && session.live && (
            <p className="px-4 py-3 text-xs text-muted border-b border-border">
              {t('agent.viewport.waitingNextScreenshot')}
            </p>
          )}
          <canvas
            ref={canvasRef}
            width={canvasW}
            height={canvasH}
            tabIndex={0}
            // eslint-disable-next-line jsx-a11y/no-interactive-element-to-noninteractive-role -- interactive remote viewport canvas requires WAI-ARIA application role for direct pointer/keyboard/paste capture
            role="application"
            aria-label={t('agent.viewport.label')}
            className={`block w-full max-w-full h-auto focus:outline-none focus:ring-2 ${isUser ? 'cursor-crosshair ring-2' : 'cursor-default'}`}
            style={{
              aspectRatio: `${canvasW} / ${canvasH}`,
              ...(isUser ? { outline: '2px solid var(--color-primary-border)' } : {}),
            }}
            onMouseDown={(e) => {
              if (!isUser) return;
              canvasRef.current?.focus();
              const { x, y } = toViewportCoords(e.clientX, e.clientY);
              sendWs({
                type: 'mouse',
                action: 'down',
                x,
                y,
                button: mouseButtonName(e.button),
                clickCount: e.detail || 1,
              });
            }}
            onMouseUp={(e) => {
              if (!isUser) return;
              const { x, y } = toViewportCoords(e.clientX, e.clientY);
              sendWs({
                type: 'mouse',
                action: 'up',
                x,
                y,
                button: mouseButtonName(e.button),
                clickCount: 1,
              });
            }}
            onMouseMove={(e) => {
              if (!isUser) return;
              const now = Date.now();
              if (now - lastMoveAtRef.current < 32) return;
              lastMoveAtRef.current = now;
              const { x, y } = toViewportCoords(e.clientX, e.clientY);
              sendWs({ type: 'mouse', action: 'move', x, y });
            }}
            onWheel={(e) => {
              if (!isUser) return;
              e.preventDefault();
              const { x, y } = toViewportCoords(e.clientX, e.clientY);
              sendWs({
                type: 'mouse',
                action: 'wheel',
                x,
                y,
                deltaX: Math.round(e.deltaX),
                deltaY: Math.round(e.deltaY),
              });
            }}
            onContextMenu={(e) => {
              if (isUser) e.preventDefault();
            }}
            onKeyDown={(e) => {
              if (!isUser) return;
              if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v') {
                return;
              }
              e.preventDefault();
              const modifiers = modifierMask(e);
              const text = e.key.length === 1 && !e.ctrlKey && !e.metaKey && !e.altKey ? e.key : undefined;
              sendWs({
                type: 'key',
                action: 'down',
                key: e.key,
                code: e.code,
                ...(text ? { text } : {}),
                ...(modifiers ? { modifiers } : {}),
              });
            }}
            onKeyUp={(e) => {
              if (!isUser) return;
              if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'v') {
                return;
              }
              e.preventDefault();
              const modifiers = modifierMask(e);
              sendWs({
                type: 'key',
                action: 'up',
                key: e.key,
                code: e.code,
                ...(modifiers ? { modifiers } : {}),
              });
            }}
            onPaste={(e) => {
              if (!isUser) return;
              e.preventDefault();
              const text = e.clipboardData?.getData('text/plain') ?? '';
              if (text) {
                sendWs({ type: 'paste', text });
              }
            }}
          />
        </div>
      )}
    </section>
  );
}
