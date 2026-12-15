import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type KeyboardEvent as ReactKeyboardEvent,
  type PointerEvent as ReactPointerEvent,
  type ReactNode,
} from 'react';
import { Link, useInRouterContext, useNavigate } from 'react-router-dom';
import { useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import { api, ApiError, streamAgentChat } from '../../../lib/api';
import { useAppStore } from '../../../store/app-store';
import type { AgentChatResponse, AgentContextInfo, AgentInputRequest, AgentThread, BrowserSession } from '../../../lib/types';
import { useWorkspaceContext } from '../../../hooks/use-workspace-context';
import { useAgentBrowser, useBrowserControl, useCloseBrowserSession } from '../hooks/use-agent-browser';
import { ActionChips } from './action-chips';
import { AgentBrowserView, browserStatusLabel, browserStepLabel, browserWaitingMessage, effectiveBrowserStatus, sanitiseStepDetail } from './agent-browser-view';
import { BrowserViewport } from './browser-viewport';
import { ChatMarkdown } from './chat-markdown';
import { InputRequestCard } from './input-request-card';

interface Msg {
  id: string;
  role: 'user' | 'agent';
  text: string;
  cards?: Array<Record<string, unknown>>;
  toolsUsed?: string[];
  createdAt?: string | null;
}
interface LiveStep { step: number; tool: string; status: 'running' | 'succeeded' | 'failed' | 'skipped' }

const PANEL_WIDTH_STORAGE_KEY = 'cios-agent-width';
const MIN_PANEL_WIDTH = 320;
const MAX_PANEL_WIDTH = 560;
const DEFAULT_PANEL_WIDTH = 368;
const KEY_RESIZE_STEP = 24;

let msgSeq = 0;
function nextMsgId(prefix = 'm'): string {
  return `${prefix}-${Date.now()}-${++msgSeq}`;
}

function clampPanelWidth(value: number): number {
  if (!Number.isFinite(value)) return DEFAULT_PANEL_WIDTH;
  return Math.max(MIN_PANEL_WIDTH, Math.min(MAX_PANEL_WIDTH, Math.round(value)));
}

function readStoredPanelWidth(): number {
  try {
    const raw = localStorage.getItem(PANEL_WIDTH_STORAGE_KEY);
    if (!raw) return DEFAULT_PANEL_WIDTH;
    const parsed = Number(raw);
    return Number.isFinite(parsed) ? clampPanelWidth(parsed) : DEFAULT_PANEL_WIDTH;
  } catch {
    return DEFAULT_PANEL_WIDTH;
  }
}

function formatTokens(n: number): string {
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`;
  return String(n);
}

function formatMsgTime(iso?: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return '';
  return d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
}

function isSafeInternalRoute(route: string): boolean {
  return route.startsWith('/') && !route.startsWith('//') && !route.includes('://');
}

function dedupeTools(tools: string[]): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const raw of tools) {
    const t = raw.trim();
    if (!t || seen.has(t)) continue;
    seen.add(t);
    out.push(t);
  }
  return out;
}

function SafeCardLink({
  to,
  inRouter,
  className,
  children,
}: {
  to: string;
  inRouter: boolean;
  className: string;
  children: ReactNode;
}) {
  if (inRouter) {
    return <Link to={to} className={className}>{children}</Link>;
  }
  return <a href={to} className={className}>{children}</a>;
}

function RouterNavigatorBridge({ onBind }: { onBind: (nav: ((to: string) => void) | null) => void }) {
  const navigate = useNavigate();
  useEffect(() => {
    onBind((to: string) => navigate(to));
    return () => onBind(null);
  }, [navigate, onBind]);
  return null;
}

// Assistant chat: docked end on desktop (resizable 320–560px), bottom sheet on mobile (spec §19).
// Talks to POST /api/v1/agent/chat/stream with fallback to POST /api/v1/agent/chat.
export function AgentChatPanel() {
  const { t } = useTranslation();
  const inRouter = useInRouterContext();
  const navigateRef = useRef<((to: string) => void) | null>(null);
  const bindNavigate = useCallback((fn: ((to: string) => void) | null) => {
    navigateRef.current = fn;
  }, []);
  const agentOpen = useAppStore((s) => s.agentOpen);
  const setAgentOpen = useAppStore((s) => s.setAgentOpen);
  const pendingAgentPrompt = useAppStore((s) => s.pendingAgentPrompt);
  const clearPendingAgentPrompt = useAppStore((s) => s.clearPendingAgentPrompt);
  const [messages, setMessages] = useState<Msg[]>(() => [
    { id: nextMsgId('init'), role: 'agent', text: t('agent.initialGreeting'), createdAt: new Date().toISOString() },
  ]);
  const [threads, setThreads] = useState<AgentThread[]>([]);
  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [contextInfo, setContextInfo] = useState<AgentContextInfo | null>(null);
  const [threadBusy, setThreadBusy] = useState(false);
  const [suggestNewChat, setSuggestNewChat] = useState(false);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [liveSteps, setLiveSteps] = useState<LiveStep[]>([]);
  const abortRef = useRef<AbortController | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [failedRetryText, setFailedRetryText] = useState<string | null>(null);
  const [copiedId, setCopiedId] = useState<string | null>(null);
  const [browserRunId, setBrowserRunId] = useState<string | null>(null);
  const [browserExpanded, setBrowserExpanded] = useState(false);
  const [inputRequests, setInputRequests] = useState<AgentInputRequest[]>([]);

  // Resizable desktop rail width (persisted in localStorage).
  const [panelWidth, setPanelWidth] = useState<number>(readStoredPanelWidth);
  const [isDesktop, setIsDesktop] = useState<boolean>(() =>
    typeof window !== 'undefined' && typeof window.matchMedia === 'function'
      ? window.matchMedia('(min-width: 1024px)').matches
      : true,
  );
  const dragRef = useRef<{ startX: number; startWidth: number } | null>(null);

  // Stick-to-bottom auto-scroll state.
  const scrollRef = useRef<HTMLDivElement | null>(null);
  const stickToBottomRef = useRef(true);
  const composerRef = useRef<HTMLTextAreaElement | null>(null);
  const turnToolsRef = useRef<string[]>([]);

  const browser = useAgentBrowser(browserRunId);
  const control = useBrowserControl();
  const closeSession = useCloseBrowserSession();
  const session: BrowserSession | undefined = browser.data ?? undefined;
  const queryClient = useQueryClient();
  const workspaceContext = useWorkspaceContext();
  const activeWorkspaceContext =
    workspaceContext &&
    (workspaceContext.jobId ||
      workspaceContext.applicationId ||
      (workspaceContext.section && workspaceContext.section !== 'dashboard'))
      ? workspaceContext
      : undefined;

  useEffect(() => {
    if (typeof window === 'undefined' || typeof window.matchMedia !== 'function') return undefined;
    const mq = window.matchMedia('(min-width: 1024px)');
    const onChange = () => setIsDesktop(mq.matches);
    onChange();
    mq.addEventListener?.('change', onChange);
    return () => mq.removeEventListener?.('change', onChange);
  }, []);

  const updatePanelWidth = useCallback((next: number) => {
    const clamped = clampPanelWidth(next);
    setPanelWidth(clamped);
    try { localStorage.setItem(PANEL_WIDTH_STORAGE_KEY, String(clamped)); } catch { /* ignore */ }
  }, []);

  const handleResizePointerDown = (e: ReactPointerEvent<HTMLButtonElement>) => {
    dragRef.current = { startX: e.clientX, startWidth: panelWidth };
    e.currentTarget.setPointerCapture?.(e.pointerId);
  };

  const handleResizePointerMove = (e: ReactPointerEvent<HTMLButtonElement>) => {
    const drag = dragRef.current;
    if (!drag) return;
    const isRtl = typeof document !== 'undefined' && document.documentElement.dir === 'rtl';
    const delta = isRtl ? (e.clientX - drag.startX) : (drag.startX - e.clientX);
    updatePanelWidth(drag.startWidth + delta);
  };

  const handleResizePointerUp = (e: ReactPointerEvent<HTMLButtonElement>) => {
    dragRef.current = null;
    e.currentTarget.releasePointerCapture?.(e.pointerId);
  };

  const handleResizeKeyDown = (e: ReactKeyboardEvent<HTMLButtonElement>) => {
    const isRtl = typeof document !== 'undefined' && document.documentElement.dir === 'rtl';
    let next: number | null = null;
    if (e.key === 'ArrowLeft') next = panelWidth + (isRtl ? -KEY_RESIZE_STEP : KEY_RESIZE_STEP);
    else if (e.key === 'ArrowRight') next = panelWidth + (isRtl ? KEY_RESIZE_STEP : -KEY_RESIZE_STEP);
    else if (e.key === 'Home') next = MIN_PANEL_WIDTH;
    else if (e.key === 'End') next = MAX_PANEL_WIDTH;
    if (next === null) return;
    e.preventDefault();
    updatePanelWidth(next);
  };

  // Auto-grow multi-line composer up to ~120px.
  useEffect(() => {
    const el = composerRef.current;
    if (!el) return;
    el.style.height = 'auto';
    el.style.height = `${Math.min(120, Math.max(38, el.scrollHeight))}px`;
  }, [input]);

  const handleLogScroll = () => {
    const node = scrollRef.current;
    if (!node) return;
    const distanceFromBottom = node.scrollHeight - node.scrollTop - node.clientHeight;
    stickToBottomRef.current = distanceFromBottom <= 48;
  };

  const lastMessageText = messages[messages.length - 1]?.text ?? '';
  const lastMessageCardCount = messages[messages.length - 1]?.cards?.length ?? 0;
  useEffect(() => {
    const node = scrollRef.current;
    if (!node || !stickToBottomRef.current) return;
    node.scrollTop = node.scrollHeight;
  }, [messages.length, lastMessageText, lastMessageCardCount, liveSteps.length, sending, error, inputRequests.length]);

  const invalidateWorkspaceForTools = useCallback((tools: string[], cards?: Array<Record<string, unknown>>) => {
    const lower = tools.map((x) => x.toLowerCase());
    const hasProfileCard = Boolean(cards?.some((c) => String(c.type ?? '').toLowerCase() === 'profile'));
    const hasProfileMutation =
      hasProfileCard ||
      lower.some((name) =>
        name === 'create_profile' ||
        name === 'switch_profile' ||
        name === 'fill_profile_from_resume' ||
        name === 'update_profile_fields' ||
        name.includes('profile'),
      );

    if (hasProfileMutation) {
      void queryClient.invalidateQueries({ queryKey: ['profiles'] });
      void queryClient.invalidateQueries({ queryKey: ['settings'] });
      void queryClient.invalidateQueries({ queryKey: ['me'] });
      void queryClient.invalidateQueries({ queryKey: ['master-resume'] });
      void queryClient.invalidateQueries({ queryKey: ['dashboard-stats'] });
    }
    if (lower.some((name) => name === 'update_settings' || name.includes('settings'))) {
      void queryClient.invalidateQueries({ queryKey: ['settings'] });
    }
    if (lower.some((name) => name === 'create_saved_search' || name.includes('saved_search'))) {
      void queryClient.invalidateQueries({ queryKey: ['saved-searches'] });
      void queryClient.invalidateQueries({ queryKey: ['jobs'] });
      void queryClient.invalidateQueries({ queryKey: ['digest'] });
    }
    if (lower.some((name) => name.includes('job') || name.includes('search') || name.includes('discover'))) {
      void queryClient.invalidateQueries({ queryKey: ['jobs'] });
      void queryClient.invalidateQueries({ queryKey: ['dashboard-stats'] });
    }
    if (lower.some((name) => name === 'update_application_status' || name.includes('apply') || name.includes('application') || name.includes('follow'))) {
      void queryClient.invalidateQueries({ queryKey: ['applications'] });
      void queryClient.invalidateQueries({ queryKey: ['dashboard-stats'] });
      void queryClient.invalidateQueries({ queryKey: ['funnel'] });
    }
    if (lower.some((name) => name === 'create_contact' || name.includes('contact'))) {
      void queryClient.invalidateQueries({ queryKey: ['contacts'] });
    }
    if (lower.some((name) => name.includes('resume') || name.includes('tailor') || name.includes('cover'))) {
      void queryClient.invalidateQueries({ queryKey: ['resumes'] });
      void queryClient.invalidateQueries({ queryKey: ['master-resume'] });
      void queryClient.invalidateQueries({ queryKey: ['cover-letters'] });
    }
  }, [queryClient]);

  const applyThreadDetail = useCallback((detail: {
    thread: AgentThread;
    messages: Array<{ id?: string; role: 'user' | 'agent'; text: string; cards?: Array<Record<string, unknown>>; toolsUsed?: string[]; createdAt?: string | null }>;
    context: AgentContextInfo;
  }) => {
    setActiveThreadId(detail.thread.id);
    setContextInfo(detail.context);
    setSuggestNewChat(false);
    setFailedRetryText(null);
    stickToBottomRef.current = true;
    if (detail.messages.length > 0) {
      setMessages(
        detail.messages.map((m) => ({
          id: m.id ?? nextMsgId('srv'),
          role: m.role,
          text: m.text,
          cards: m.cards,
          toolsUsed: m.toolsUsed,
          createdAt: m.createdAt ?? null,
        })),
      );
    } else {
      setMessages([{ id: nextMsgId('init'), role: 'agent', text: t('agent.initialGreeting'), createdAt: new Date().toISOString() }]);
    }
  }, [t]);

  const refreshThreads = useCallback(async (loadDetail = false) => {
    if (typeof api.listAgentThreads !== 'function') return;
    try {
      const list = await api.listAgentThreads();
      setThreads(list.threads ?? []);
      const targetId = list.activeThreadId ?? list.threads?.[0]?.id ?? null;
      if (loadDetail && targetId && typeof api.getAgentThread === 'function') {
        const detail = await api.getAgentThread(targetId);
        applyThreadDetail(detail);
      } else if (targetId && !activeThreadId) {
        setActiveThreadId(targetId);
      }
    } catch {
      // Best-effort: panel still works even if thread listing fails.
    }
  }, [activeThreadId, applyThreadDetail]);

  useEffect(() => {
    if (!agentOpen || typeof api.listAgentThreads !== 'function') return undefined;
    let cancelled = false;
    void (async () => {
      try {
        const list = await api.listAgentThreads();
        if (cancelled) return;
        setThreads(list.threads ?? []);
        const targetId = list.activeThreadId ?? list.threads?.[0]?.id ?? null;
        if (targetId && typeof api.getAgentThread === 'function') {
          const detail = await api.getAgentThread(targetId);
          if (!cancelled) applyThreadDetail(detail);
        }
      } catch {
        // Best-effort: panel still works even if thread listing fails.
      }
    })();
    return () => { cancelled = true; };
  }, [agentOpen, applyThreadDetail]);

  const refreshInputRequests = useCallback(async () => {
    if (typeof api.listInputRequests !== 'function') return;
    try {
      const res = await api.listInputRequests();
      const items = Array.isArray(res)
        ? res
        : ((res as { items?: AgentInputRequest[] } | null)?.items ?? []);
      const pending = items.filter((req) => req && req.status === 'pending');
      setInputRequests((prev) => (prev.length === 0 && pending.length === 0 ? prev : pending));
    } catch {
      // Best-effort: panel still works even if input-requests listing fails.
    }
  }, []);

  useEffect(() => {
    if (!agentOpen || typeof api.listInputRequests !== 'function') return undefined;
    let cancelled = false;
    void (async () => {
      try {
        const res = await api.listInputRequests();
        if (cancelled) return;
        const items = Array.isArray(res)
          ? res
          : ((res as { items?: AgentInputRequest[] } | null)?.items ?? []);
        const pending = items.filter((req) => req && req.status === 'pending');
        setInputRequests((prev) => (prev.length === 0 && pending.length === 0 ? prev : pending));
      } catch {
        // Best-effort: panel still works even if input-requests listing fails.
      }
    })();
    return () => { cancelled = true; };
  }, [agentOpen]);

  const effectiveSessionStatus = session ? effectiveBrowserStatus(session) : null;
  const prevSessionStatusRef = useRef<string | null>(null);
  useEffect(() => {
    const prev = prevSessionStatusRef.current;
    prevSessionStatusRef.current = effectiveSessionStatus;
    if (agentOpen && effectiveSessionStatus === 'waiting-for-user' && prev !== 'waiting-for-user') {
      void refreshInputRequests();
    }
  }, [agentOpen, effectiveSessionStatus, refreshInputRequests]);

  async function handleAnswerInputRequest(
    requestId: string,
    answers: Record<string, string>,
    saveToMemory: boolean,
  ) {
    if (typeof api.answerInputRequest !== 'function') return;
    await api.answerInputRequest(requestId, answers, saveToMemory);
    setInputRequests((prev) => prev.filter((item) => item.id !== requestId));
    void queryClient.invalidateQueries({ queryKey: ['agent-browser'] });
  }

  async function handleCancelInputRequest(requestId: string) {
    if (typeof api.cancelInputRequest !== 'function') return;
    await api.cancelInputRequest(requestId);
    setInputRequests((prev) => prev.filter((item) => item.id !== requestId));
    void queryClient.invalidateQueries({ queryKey: ['agent-browser'] });
  }

  async function handleNewChat() {
    if (threadBusy || sending) return;
    if (typeof api.createAgentThread !== 'function') {
      setMessages([{ id: nextMsgId('init'), role: 'agent', text: t('agent.initialGreeting'), createdAt: new Date().toISOString() }]);
      setSuggestNewChat(false);
      return;
    }
    setThreadBusy(true);
    setError(null);
    setFailedRetryText(null);
    try {
      const detail = await api.createAgentThread();
      applyThreadDetail(detail);
      await refreshThreads(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t('agent.unavailable'));
    } finally {
      setThreadBusy(false);
    }
  }

  async function handleSelectThread(threadId: string) {
    if (!threadId || threadId === activeThreadId || threadBusy || sending) return;
    if (typeof api.activateAgentThread !== 'function') return;
    setThreadBusy(true);
    setError(null);
    setFailedRetryText(null);
    try {
      const detail = await api.activateAgentThread(threadId);
      applyThreadDetail(detail);
      await refreshThreads(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t('agent.unavailable'));
    } finally {
      setThreadBusy(false);
    }
  }

  async function handleClearChat() {
    if (threadBusy || sending) return;
    if (!activeThreadId || typeof api.clearAgentThread !== 'function') {
      setMessages([{ id: nextMsgId('init'), role: 'agent', text: t('agent.initialGreeting'), createdAt: new Date().toISOString() }]);
      setContextInfo(null);
      setSuggestNewChat(false);
      return;
    }
    setThreadBusy(true);
    setError(null);
    setFailedRetryText(null);
    try {
      const detail = await api.clearAgentThread(activeThreadId);
      applyThreadDetail(detail);
      await refreshThreads(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t('agent.unavailable'));
    } finally {
      setThreadBusy(false);
    }
  }

  async function handleDeleteChat() {
    if (!activeThreadId || threadBusy || sending || typeof api.deleteAgentThread !== 'function') return;
    setThreadBusy(true);
    setError(null);
    setFailedRetryText(null);
    try {
      const list = await api.deleteAgentThread(activeThreadId);
      setThreads(list.threads ?? []);
      const nextId = list.activeThreadId ?? list.threads?.[0]?.id ?? null;
      if (nextId && typeof api.getAgentThread === 'function') {
        const detail = await api.getAgentThread(nextId);
        applyThreadDetail(detail);
      } else {
        setActiveThreadId(null);
        setContextInfo(null);
        setMessages([{ id: nextMsgId('init'), role: 'agent', text: t('agent.initialGreeting'), createdAt: new Date().toISOString() }]);
      }
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t('agent.unavailable'));
    } finally {
      setThreadBusy(false);
    }
  }

  async function handleCompactChat() {
    if (!activeThreadId || threadBusy || sending || typeof api.compactAgentThread !== 'function') return;
    setThreadBusy(true);
    setError(null);
    try {
      const detail = await api.compactAgentThread(activeThreadId);
      applyThreadDetail(detail);
      await refreshThreads(false);
    } catch (err) {
      setError(err instanceof ApiError ? err.message : t('agent.unavailable'));
    } finally {
      setThreadBusy(false);
    }
  }

  useEffect(() => {
    if (!sending) return undefined;
    const timer = setInterval(() => {
      void queryClient.invalidateQueries({ queryKey: ['agent-browser'] });
    }, 2000);
    return () => clearInterval(timer);
  }, [sending, queryClient]);

  useEffect(() => () => abortRef.current?.abort(), []);

  async function endSession() {
    if (!session) return;
    try {
      await closeSession.mutateAsync(session.runId);
    } catch {
      // Best-effort: session may already be gone.
    }
    setBrowserRunId(null);
    setBrowserExpanded(false);
  }
  const sendMessageRef = useRef<((text: string) => Promise<void>) | null>(null);

  useEffect(() => {
    if (!agentOpen || !pendingAgentPrompt || sending || threadBusy) return;
    const prompt = pendingAgentPrompt.trim();
    clearPendingAgentPrompt();
    if (prompt) {
      void sendMessageRef.current?.(prompt);
    }
  }, [agentOpen, pendingAgentPrompt, sending, threadBusy, clearPendingAgentPrompt]);

  if (!agentOpen) return null;

  function handleStop() {
    abortRef.current?.abort();
    abortRef.current = null;
  }

  async function handleCopyBubble(msg: Msg) {
    try {
      await navigator.clipboard.writeText(msg.text);
      setCopiedId(msg.id);
      window.setTimeout(() => {
        setCopiedId((cur) => (cur === msg.id ? null : cur));
      }, 1800);
    } catch {
      // Clipboard unavailable in restricted context.
    }
  }

  async function sendMessage(text: string, opts?: { skipUserEcho?: boolean }) {
    if (!text || sending || threadBusy) return;
    setError('');
    setFailedRetryText(null);
    setSending(true);
    setLiveSteps([]);
    turnToolsRef.current = [];
    stickToBottomRef.current = true;
    if (!opts?.skipUserEcho) {
      setMessages((m) => [...m, { id: nextMsgId('u'), role: 'user', text, createdAt: new Date().toISOString() }]);
    }

    const streamed = await streamReply(text);
    if (!streamed) {
      try {
        const res: AgentChatResponse = activeWorkspaceContext
          ? await api.agentChat(text, undefined, undefined, activeThreadId ?? undefined, activeWorkspaceContext)
          : activeThreadId
            ? await api.agentChat(text, undefined, undefined, activeThreadId)
            : await api.agentChat(text);
        if (res.browserRunId) setBrowserRunId(res.browserRunId);
        if (res.threadId) setActiveThreadId(res.threadId);
        if (res.context) setContextInfo(res.context);
        const usedTools = dedupeTools([...(res.toolsUsed ?? []), ...(res.actionsTaken ?? [])]);
        if (usedTools.includes('apply_to_job')) setSuggestNewChat(true);
        if (usedTools.length > 0 || (res.cards && res.cards.length > 0)) {
          invalidateWorkspaceForTools(usedTools, res.cards);
        }
        setMessages((m) => [
          ...m,
          {
            id: nextMsgId('a'),
            role: 'agent',
            text: res.reply,
            cards: res.cards,
            toolsUsed: usedTools.length > 0 ? usedTools : undefined,
            createdAt: new Date().toISOString(),
          },
        ]);
      } catch (err) {
        setError(err instanceof ApiError ? err.message : t('agent.unavailable'));
        setFailedRetryText(text);
      }
    }
    abortRef.current = null;
    setLiveSteps([]);
    void refreshThreads(false);
    void refreshInputRequests();
    setSending(false);
  }
  sendMessageRef.current = (text: string) => sendMessage(text);

  /** Read the SSE body into the message list. Returns false when the
   * stream could not be used at all, so the caller can fall back. */
  async function streamReply(text: string): Promise<boolean> {
    const controller = new AbortController();
    abortRef.current = controller;
    let res: Response;
    try {
      res = activeWorkspaceContext
        ? await streamAgentChat(text, undefined, undefined, activeThreadId ?? undefined, controller.signal, activeWorkspaceContext)
        : await streamAgentChat(text, undefined, undefined, activeThreadId ?? undefined, controller.signal);
    } catch {
      return controller.signal.aborted;
    }
    if (!res.ok || !res.body) return controller.signal.aborted;
    if (!(res.headers.get('content-type') ?? '').includes('text/event-stream')) return controller.signal.aborted;

    // Only create the assistant bubble once the first visible token or card arrives,
    // preventing an empty placeholder box while the model is thinking.
    const streamMsgId = nextMsgId('a');
    const ensureAndUpdate = (fn: (msg: Msg) => Msg) => {
      setMessages((prev) => {
        const idx = prev.findIndex((item) => item.id === streamMsgId);
        if (idx === -1) {
          const initial: Msg = { id: streamMsgId, role: 'agent', text: '', createdAt: new Date().toISOString() };
          return [...prev, fn(initial)];
        }
        return prev.map((item, i) => (i === idx ? fn(item) : item));
      });
    };

    const reader = res.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let sawFrame = false;
    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        let split = buffer.indexOf('\n\n');
        while (split !== -1) {
          const block = buffer.slice(0, split);
          buffer = buffer.slice(split + 2);
          sawFrame = handleFrame(block, ensureAndUpdate, text) || sawFrame;
          split = buffer.indexOf('\n\n');
        }
      }
    } catch {
      // Keep whatever arrived; caller falls back only when nothing usable arrived.
    } finally {
      reader.cancel().catch(() => {});
    }
    return sawFrame || controller.signal.aborted;
  }

  function handleFrame(
    block: string,
    updateMsg: (fn: (msg: Msg) => Msg) => void,
    originalText: string,
  ): boolean {
    const lines = block.split('\n');
    const event = lines.find((l) => l.startsWith('event: '))?.slice(7).trim();
    const dataLine = lines.find((l) => l.startsWith('data: '))?.slice(6);
    if (!event || !dataLine) return false;
    let payload: Record<string, unknown>;
    try { payload = JSON.parse(dataLine) as Record<string, unknown>; } catch { return false; }

    if (event === 'token' || event === 'delta') {
      const chunk = typeof payload.text === 'string' ? payload.text : '';
      if (chunk) updateMsg((m) => ({ ...m, text: m.text + chunk }));
      return true;
    }
    if (event === 'tool_start') {
      const tool = typeof payload.tool === 'string' ? payload.tool : 'tool';
      const step = typeof payload.step === 'number' ? payload.step : 1;
      turnToolsRef.current = dedupeTools([...turnToolsRef.current, tool]);
      setLiveSteps((prev) => [...prev.filter((s) => s.step !== step), { step, tool, status: 'running' }]);
      return true;
    }
    if (event === 'tool_result') {
      const tool = typeof payload.tool === 'string' ? payload.tool : 'tool';
      const step = typeof payload.step === 'number' ? payload.step : 1;
      const st = payload.status === 'failed' || payload.status === 'skipped' ? payload.status : 'succeeded';
      turnToolsRef.current = dedupeTools([...turnToolsRef.current, tool]);
      setLiveSteps((prev) => {
        const exists = prev.some((s) => s.step === step);
        if (!exists) return [...prev, { step, tool, status: st }];
        return prev.map((s) => (s.step === step ? { ...s, status: st } : s));
      });
      if (st === 'succeeded') invalidateWorkspaceForTools([tool]);
      return true;
    }
    if (event === 'card' && payload.card && typeof payload.card === 'object') {
      const card = payload.card as Record<string, unknown>;
      updateMsg((m) => ({ ...m, cards: [...(m.cards ?? []), card] }));
      if (String(card.type ?? '').toLowerCase() === 'profile') {
        invalidateWorkspaceForTools([], [card]);
      }
      return true;
    }
    if (event === 'ui_action') {
      const action = (payload.action && typeof payload.action === 'object'
        ? (payload.action as Record<string, unknown>)
        : payload);
      const route = typeof action.route === 'string' ? action.route : '';
      if (action.type === 'ui_navigate' && isSafeInternalRoute(route) && navigateRef.current) {
        navigateRef.current(route);
      }
      return true;
    }
    if (event === 'error') {
      setError(typeof payload.message === 'string' ? payload.message : t('agent.unavailable'));
      setFailedRetryText(originalText);
      return true;
    }
    if (event === 'started') {
      return true;
    }
    if (event === 'done') {
      if (typeof payload.browserRunId === 'string') setBrowserRunId(payload.browserRunId);
      if (typeof payload.threadId === 'string') setActiveThreadId(payload.threadId);
      if (payload.context && typeof payload.context === 'object') {
        setContextInfo(payload.context as AgentContextInfo);
      }
      const payloadTools = [
        ...(Array.isArray(payload.toolsUsed) ? payload.toolsUsed.filter((x): x is string => typeof x === 'string') : []),
        ...(Array.isArray(payload.actionsTaken) ? payload.actionsTaken.filter((x): x is string => typeof x === 'string') : []),
      ];
      const mergedTools = dedupeTools([...turnToolsRef.current, ...payloadTools]);
      if (mergedTools.includes('apply_to_job')) {
        setSuggestNewChat(true);
      }
      if (mergedTools.length > 0) {
        invalidateWorkspaceForTools(mergedTools);
        updateMsg((m) => ({ ...m, toolsUsed: mergedTools }));
      }
      return true;
    }
    return event === 'step';
  }

  async function send(e?: React.FormEvent) {
    e?.preventDefault();
    const text = input.trim();
    if (!text || sending || threadBusy) return;
    setInput('');
    await sendMessage(text);
  }

  function handleComposerKeyDown(e: ReactKeyboardEvent<HTMLTextAreaElement>) {
    if (e.key !== 'Enter' || e.shiftKey) return;
    if (e.nativeEvent.isComposing) return;
    e.preventDefault();
    void send();
  }

  function renderStructuredCard(c: Record<string, unknown>, idx: number) {
    const cardType = typeof c.type === 'string' ? c.type.toLowerCase() : '';
    const jobId = typeof c.jobId === 'string' && c.jobId ? c.jobId : (cardType === 'job' && typeof c.id === 'string' ? c.id : '');
    const appId = typeof c.applicationId === 'string' && c.applicationId ? c.applicationId : (cardType === 'application' && typeof c.id === 'string' ? c.id : '');
    const isProfileCard = cardType === 'profile';
    const explicitRoute = typeof c.route === 'string' && isSafeInternalRoute(c.route) ? c.route : '';
    const primaryHref = explicitRoute || (jobId ? `/jobs/${jobId}` : appId ? `/applications/${appId}` : isProfileCard ? '/settings?section=profile' : cardType === 'tailored-resume' ? '/resume' : '');
    const titleText = String(c.title ?? t('agent.actionFallback'));
    const matchScore = typeof c.matchScore === 'number' ? Math.round(c.matchScore) : null;

    return (
      <div key={idx} className="mt-2 rounded border border-border p-2.5 text-xs" style={{ background: 'var(--color-surface)', color: 'var(--color-ink)' }}>
        <div className="flex items-start justify-between gap-2">
          {primaryHref ? (
            <SafeCardLink to={primaryHref} inRouter={inRouter} className="font-semibold underline text-ink">
              {titleText}
            </SafeCardLink>
          ) : (
            <strong>{titleText}</strong>
          )}
          {matchScore !== null && (
            <span
              className="shrink-0 rounded-full px-1.5 py-0.5 text-[11px] font-semibold tabular-nums"
              style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)' }}
            >
              {matchScore}%
            </span>
          )}
        </div>
        {typeof c.trustScore === 'number' ? (
          <p className="mt-1 font-semibold">{c.trustScore}/100 · {String(c.verdict ?? '')}</p>
        ) : null}
        {c.description ? <p className="mt-1 text-muted">{String(c.description)}</p> : null}
        {(jobId || appId || isProfileCard || cardType === 'tailored-resume') && (
          <div className="mt-2 flex flex-wrap gap-2">
            {jobId && (
              <>
                <SafeCardLink to={`/jobs/${jobId}`} inRouter={inRouter} className="font-semibold underline text-primary">
                  {t('jobs.viewJob')}
                </SafeCardLink>
                <SafeCardLink to={`/resume?jobId=${jobId}`} inRouter={inRouter} className="font-semibold underline text-primary">
                  {t('resume.tailorButton')}
                </SafeCardLink>
              </>
            )}
            {appId && (
              <SafeCardLink to={`/applications/${appId}`} inRouter={inRouter} className="font-semibold underline text-primary">
                {t('agent.cards.openApplication')}
              </SafeCardLink>
            )}
            {isProfileCard && (
              <SafeCardLink to="/settings?section=profile" inRouter={inRouter} className="font-semibold underline text-primary">
                {t('agent.cards.openProfile')}
              </SafeCardLink>
            )}
            {cardType === 'tailored-resume' && !jobId && (
              <SafeCardLink to="/resume" inRouter={inRouter} className="font-semibold underline text-primary">
                {t('agent.cards.openResume')}
              </SafeCardLink>
            )}
          </div>
        )}
      </div>
    );
  }

  const hasUserMessages = messages.some((m) => m.role === 'user');
  const showContextMeter = Boolean(contextInfo && (contextInfo.usedTokens > 0 || contextInfo.hasSummary));
  const lastMsg = messages[messages.length - 1];
  const awaitingFirstToken = sending && (!lastMsg || lastMsg.role === 'user' || (!lastMsg.text && !(lastMsg.cards?.length)));

  return (
    <>
      {inRouter && <RouterNavigatorBridge onBind={bindNavigate} />}
      <div
        aria-hidden="true"
        className="fixed inset-0 z-40 lg:hidden"
        style={{ background: 'var(--color-overlay)' }}
        onClick={() => setAgentOpen(false)}
      />
      <aside
        aria-label={t('agent.title')}
        className="fixed inset-x-0 bottom-0 z-50 flex max-h-[82vh] flex-col overflow-hidden rounded-t-2xl border border-border shadow-xl lg:sticky lg:top-[52px] lg:inset-auto lg:z-20 lg:h-[calc(100vh-52px)] lg:max-h-none lg:shrink-0 lg:rounded-none lg:border-y-0 lg:border-e-0 lg:border-s lg:shadow-none"
        style={{
          background: 'var(--color-surface)',
          ...(isDesktop ? { width: `${panelWidth}px` } : {}),
        }}
      >
        {/* Keyboard & pointer resizable split handle (desktop only) */}
        <button
          type="button"
          aria-label={t('agent.resizePanelAria')}
          data-testid="agent-panel-resizer"
          onPointerDown={handleResizePointerDown}
          onPointerMove={handleResizePointerMove}
          onPointerUp={handleResizePointerUp}
          onPointerCancel={handleResizePointerUp}
          onKeyDown={handleResizeKeyDown}
          className="hidden border-0 bg-transparent p-0 lg:block"
          style={{
            position: 'absolute',
            insetBlock: 0,
            insetInlineStart: 0,
            width: '6px',
            cursor: 'col-resize',
            zIndex: 30,
            touchAction: 'none',
          }}
        />
        <div aria-hidden="true" className="mx-auto mt-2 h-1 w-10 shrink-0 rounded-full bg-border lg:hidden" />
        <div className="flex items-center justify-between border-b border-border px-4 py-2.5">
          <div className="flex items-center gap-2">
            <h2 className="text-sm font-semibold text-ink">{t('agent.title')}</h2>
            <span
              className="rounded-full px-2 py-0.5 text-xs font-semibold"
              style={{ background: 'var(--color-success-bg)', color: 'var(--color-success)' }}
            >
              {t('agent.ready')}
            </span>
          </div>
          <button type="button" className="btn-ghost px-2.5 py-1 text-xs" onClick={() => setAgentOpen(false)} aria-label={t('agent.closeAria')}>{t('agent.close')}</button>
        </div>
        {(threads.length > 0 || activeThreadId) && (
          <div className="space-y-1.5 border-b border-border px-3 py-2" style={{ background: 'var(--color-surface-muted)' }}>
            <div className="flex flex-wrap items-center gap-1.5">
              <select
                aria-label={t('agent.threads.switchAria')}
                className="input h-8 min-w-0 flex-1 basis-full truncate py-0 text-xs sm:basis-auto"
                value={activeThreadId ?? ''}
                disabled={threadBusy || sending}
                onChange={(e) => void handleSelectThread(e.target.value)}
              >
                {threads.map((th) => (
                  <option key={th.id} value={th.id}>
                    {th.title} ({th.messageCount})
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="btn-soft shrink-0 px-2.5 py-1 text-xs"
                style={{ minHeight: '32px' }}
                disabled={threadBusy || sending}
                aria-label={t('agent.threads.newChatAria')}
                onClick={() => void handleNewChat()}
              >
                {t('agent.threads.newChat')}
              </button>
              <button
                type="button"
                className="btn-ghost shrink-0 px-2 py-1 text-xs"
                style={{ minHeight: '32px' }}
                disabled={threadBusy || sending || !hasUserMessages}
                aria-label={t('agent.threads.clearChatAria')}
                onClick={() => void handleClearChat()}
              >
                {t('agent.threads.clearChat')}
              </button>
              <button
                type="button"
                className="btn-ghost shrink-0 px-2 py-1 text-xs hover:text-error"
                style={{ minHeight: '32px' }}
                disabled={threadBusy || sending || !activeThreadId || (threads.length <= 1 && !hasUserMessages)}
                aria-label={t('agent.threads.deleteChatAria')}
                onClick={() => void handleDeleteChat()}
              >
                {t('agent.threads.deleteChat')}
              </button>
            </div>
            {showContextMeter && contextInfo && (
              <div className="flex items-center justify-between gap-2 text-xs text-muted">
                <div className="min-w-0 flex-1">
                  <div className="flex items-center justify-between gap-1">
                    <span className="truncate">
                      {t('agent.threads.contextUsage', {
                        used: formatTokens(contextInfo.usedTokens),
                        budget: formatTokens(contextInfo.budgetTokens),
                        pct: contextInfo.fillPct,
                      })}
                    </span>
                    {contextInfo.hasSummary && (
                      <span className="rounded px-1.5 py-0.5 text-[11px] font-medium" style={{ background: 'var(--color-surface)', color: 'var(--color-ink)' }}>
                        {t('agent.threads.compactedBadge')}
                      </span>
                    )}
                  </div>
                  <div className="mt-1 h-1 w-full overflow-hidden rounded-full" style={{ background: 'var(--color-border)' }}>
                    <div
                      className="h-full rounded-full transition-all"
                      style={{
                        width: `${Math.min(100, Math.max(0, contextInfo.fillPct))}%`,
                        background: contextInfo.fillPct >= 75 ? 'var(--color-warning)' : 'var(--color-accent)',
                      }}
                    />
                  </div>
                </div>
                <button
                  type="button"
                  className="btn-ghost shrink-0 px-2 py-0.5 text-xs"
                  style={{ minHeight: '28px' }}
                  disabled={threadBusy || sending || contextInfo.messageCount < 2}
                  aria-label={t('agent.threads.compactAria')}
                  onClick={() => void handleCompactChat()}
                >
                  {t('agent.threads.compact')}
                </button>
              </div>
            )}
          </div>
        )}
        <ActionChips
          workspaceContext={workspaceContext}
          disabled={sending || threadBusy}
          onSelect={(message) => void sendMessage(message)}
        />
        <div
          ref={scrollRef}
          onScroll={handleLogScroll}
          className="flex min-h-0 flex-1 flex-col overflow-y-auto px-4 py-3"
          role="log"
          aria-live="polite"
        >
          {messages.map((m) => {
            const isUser = m.role === 'user';
            const timeLabel = formatMsgTime(m.createdAt);
            return (
              <article
                key={m.id}
                data-testid={`agent-msg-${m.role}`}
                className={`mb-3 max-w-[88%] rounded-xl px-3.5 py-2.5 text-sm ${isUser ? 'self-end' : 'self-start border border-border'}`}
                style={{
                  background: isUser ? 'var(--color-primary-fill, var(--color-accent))' : 'var(--color-surface-muted)',
                  color: isUser ? 'var(--color-on-primary-fill, var(--color-on-accent))' : 'var(--color-ink)',
                }}
              >
                <div className="mb-1 flex items-center justify-between gap-2 text-[11px] opacity-80">
                  <span className="font-semibold">
                    {isUser ? t('agent.roles.you') : t('agent.roles.assistant')}
                  </span>
                  <div className="flex items-center gap-2">
                    {timeLabel && <time dateTime={m.createdAt ?? undefined} className="tabular-nums">{timeLabel}</time>}
                    {m.text.trim().length > 0 && (
                      <button
                        type="button"
                        className="rounded px-1 font-semibold hover:underline"
                        style={{ color: 'inherit' }}
                        aria-label={t('agent.copyMessageAria')}
                        onClick={() => void handleCopyBubble(m)}
                      >
                        {copiedId === m.id ? t('agent.copied') : t('agent.copy')}
                      </button>
                    )}
                  </div>
                </div>
                {m.toolsUsed && m.toolsUsed.length > 0 && (
                  <div className="mb-1.5 flex flex-wrap gap-1" data-testid="agent-msg-tools">
                    {m.toolsUsed.map((tool) => (
                      <span
                        key={tool}
                        className="rounded-full border border-border px-2 py-0.5 font-mono text-[11px] text-muted"
                        style={{ background: 'var(--color-surface)' }}
                      >
                        {tool}
                      </span>
                    ))}
                  </div>
                )}
                <ChatMarkdown text={m.text} variant={isUser ? 'user' : 'agent'} />
                {m.cards?.map((c, j) => renderStructuredCard(c, j))}
              </article>
            );
          })}
          {liveSteps.length > 0 && (
            <div className="mb-2 flex flex-wrap gap-1.5" aria-live="polite">
              {liveSteps.map((s) => (
                <span
                  key={`${s.step}-${s.tool}`}
                  className="rounded-full border border-border px-2 py-0.5 font-mono text-[11px] font-medium text-muted"
                  style={{ background: 'var(--color-surface-muted)' }}
                >
                  {s.status === 'running'
                    ? t('agent.runningTool', { tool: s.tool })
                    : t('agent.completedTool', { tool: s.tool, status: s.status })}
                </span>
              ))}
            </div>
          )}
          {awaitingFirstToken && (
            <div
              role="status"
              data-testid="agent-thinking-indicator"
              className="mb-3 inline-flex items-center gap-2 self-start rounded-xl border border-border px-3.5 py-2 text-xs font-medium text-muted"
              style={{ background: 'var(--color-surface-muted)' }}
            >
              <span className="h-2 w-2 animate-pulse rounded-full" style={{ background: 'var(--color-primary)' }} aria-hidden="true" />
              <span>{t('agent.thinking')}</span>
            </div>
          )}
          {suggestNewChat && (
            <div className="mb-2 flex items-center justify-between gap-2 rounded-lg border border-border px-3 py-2 text-xs" style={{ background: 'var(--color-surface-muted)' }}>
              <span className="text-ink">{t('agent.threads.startFreshAfterApply')}</span>
              <button
                type="button"
                className="btn-soft shrink-0 px-2 py-1 text-[11px]"
                disabled={threadBusy || sending}
                onClick={() => void handleNewChat()}
              >
                {t('agent.threads.newChat')}
              </button>
            </div>
          )}
          {error && (
            <div
              role="alert"
              className="mb-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border px-3 py-2 text-xs font-medium"
              style={{ background: 'var(--color-error-bg)', color: 'var(--color-error)' }}
            >
              <span className="min-w-0 flex-1 break-words">{error}</span>
              {failedRetryText && (
                <button
                  type="button"
                  className="btn-secondary shrink-0 px-2.5 py-1 text-xs"
                  disabled={sending || threadBusy}
                  onClick={() => void sendMessage(failedRetryText, { skipUserEcho: true })}
                >
                  {t('common.retry')}
                </button>
              )}
            </div>
          )}
        </div>
        {session && (
          <section aria-label={t('agent.browserAutomation')} className="border-t border-border px-4 py-3">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-semibold text-ink">{t('agent.browserAutomationTitle', { status: browserStatusLabel(effectiveBrowserStatus(session)) })}</h3>
              <button type="button" className="btn-secondary" onClick={() => setBrowserExpanded(true)}>{t('agent.openFullScreen')}</button>
            </div>
            {session.status === 'completed' && (
              <p className="mt-1 text-xs font-semibold text-ink">{t('agent.recordedCompleted')}</p>
            )}
            {effectiveBrowserStatus(session) === 'waiting-for-user' && session.control !== 'user' && session.status !== 'completed' && (
              <p className="mt-1 text-xs font-semibold" style={{ color: 'var(--color-warning)' }}>
                {t('agent.needsYou')}
              </p>
            )}
            {session.control === 'user' && session.status !== 'completed' && (
              <p className="mt-1 text-xs font-semibold text-ink">
                {t('agent.userControlBanner')}
              </p>
            )}
            {browserWaitingMessage(session) && (
              <p className="mt-1 break-words text-xs font-semibold text-ink">{browserWaitingMessage(session)}</p>
            )}
            <p className="mt-1 truncate text-xs text-muted" title={session.currentUrl}>
              {session.jobTitle ? `${session.jobTitle} · ` : ''}{session.currentUrl || t('agent.noPageOpen')}
            </p>
            {(session.latestScreenshot || session.live) && (
              <BrowserViewport
                session={session}
                compact
                streamEnabled={!browserExpanded}
                onSessionUpdate={(updated) => {
                  queryClient.setQueryData(['agent-browser', updated.runId], updated);
                  queryClient.setQueryData(['agent-browser', 'latest'], updated);
                }}
                onExpand={() => setBrowserExpanded(true)}
              />
            )}
            {!session.live && session.liveError && (
              <p className="mt-2 text-xs text-muted">{t('agent.browserUnavailable', { error: session.liveError })}</p>
            )}
            <div className="mt-2 flex flex-wrap gap-2">
              {session.paused ? (
                <button type="button" className="btn-secondary" disabled={control.isPending}
                  onClick={() => control.mutate({ runId: session.runId, action: 'resume' })}>{t('agent.resume')}</button>
              ) : (
                <button type="button" className="btn-secondary" disabled={control.isPending || session.control === 'user'}
                  onClick={() => control.mutate({ runId: session.runId, action: 'pause' })}>{t('agent.pause')}</button>
              )}
              {session.control === 'agent' ? (
                <button type="button" className="btn-secondary" disabled={control.isPending}
                  onClick={() => control.mutate({ runId: session.runId, action: 'take-over' })}>{t('agent.takeOver')}</button>
              ) : (
                <button type="button" className="btn-primary" disabled={control.isPending}
                  onClick={() => control.mutate({ runId: session.runId, action: 'hand-back' })}>{t('agent.handBack')}</button>
              )}
              <button type="button" className="btn-secondary" disabled={closeSession.isPending}
                onClick={() => void endSession()}>{t('agent.endSession')}</button>
            </div>
            <ol className="mt-2 space-y-1" aria-label={t('agent.recentStepsLabel')}>
              {[...session.steps].slice(-3).reverse().map((step) => {
                const detail = sanitiseStepDetail(step.detail);
                return (
                  <li key={step.seq} className="break-words text-xs text-muted">
                    <span className="font-semibold text-ink">{browserStepLabel(step.action)}</span>
                    {detail ? ` — ${detail}` : ''}
                  </li>
                );
              })}
            </ol>
          </section>
        )}
        {inputRequests.length > 0 && (
          <div
            className="max-h-[45%] space-y-2 overflow-y-auto border-t border-border px-3 py-2.5"
            style={{ background: 'var(--color-surface-muted)' }}
            aria-label={t('agent.inputRequest.sectionAria')}
          >
            {inputRequests.map((req) => (
              <InputRequestCard
                key={req.id}
                request={req}
                onSubmit={handleAnswerInputRequest}
                onCancel={handleCancelInputRequest}
              />
            ))}
          </div>
        )}
        <form onSubmit={(e) => void send(e)} className="border-t border-border p-3">
          <label htmlFor="agent-input" className="sr-only">{t('agent.inputLabel')}</label>
          <div className="flex items-end gap-2">
            <textarea
              ref={composerRef}
              id="agent-input"
              rows={1}
              className="input flex-1 resize-none py-2 text-sm leading-snug"
              style={{ minHeight: '38px', maxHeight: '120px' }}
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={handleComposerKeyDown}
              placeholder={t('agent.inputPlaceholder')}
              disabled={sending || threadBusy}
            />
            {sending ? (
              <button type="button" className="btn-secondary shrink-0" onClick={handleStop} aria-label={t('agent.stopAria')}>{t('agent.stop')}</button>
            ) : (
              <button type="submit" className="btn-primary shrink-0" disabled={threadBusy || !input.trim()}>{t('agent.send')}</button>
            )}
          </div>
          <p className="mt-1 text-[11px] text-muted">{t('agent.composerHint')}</p>
        </form>
      </aside>
      {browserExpanded && session && (
        <AgentBrowserView session={session} onClose={() => setBrowserExpanded(false)}
          onSessionEnded={() => { setBrowserRunId(null); setBrowserExpanded(false); }} />
      )}
    </>
  );
}
