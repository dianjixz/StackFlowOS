/**
 * store.ts — one live snapshot + SSE reducer for the React console.
 *
 * The server is the source of truth.  The store keeps the latest `/api/state`
 * snapshot, folds the event stream into it (chat deltas, event ticker, lastSeq)
 * and refetches the snapshot (debounced) for structural changes.
 *
 * State is immutable: every reducer produces a new object so React's
 * `useSyncExternalStore` sees a new snapshot.
 */

import { useCallback, useRef, useSyncExternalStore } from 'react';
import { api } from '../api/client';

/* ------------------------------------------------------------------ */
/* data shapes (the server sends more fields; these are the ones the   */
/* console reads today — extend here, never inline in a screen)        */
/* ------------------------------------------------------------------ */

export interface ChatMessage {
  id: string;
  role: string;
  text: string;
  ts: number;
  agent_id?: string | null;
  pending?: boolean;
  error?: boolean;
  tool_calls?: ToolCall[];
  meta?: { tools?: ToolCall[]; [key: string]: unknown };
}

/** A conversation topic in the main chat (not an Agent thread). */
export interface ChatThread {
  id: string;
  title: string;
  title_auto?: boolean;
  created_at: number;
  updated_at: number;
  archived: boolean;
  message_count: number;
  user_turns?: number;
  last_message?: string;
  busy: boolean;
  active: boolean;
}

export interface ToolCall {
  id?: string;
  /** Astryx-style name, or the backend's `tool` field. */
  name?: string;
  tool?: string;
  args?: unknown;
  result?: unknown;
  status?: string;
  /** Final state of the call: done / error / running. */
  state?: string;
  duration_ms?: number;
}

export interface ProjectCounts {
  todo?: number;
  doing?: number;
  review?: number;
  done?: number;
  blocked?: number;
}

export interface Project {
  id: string;
  name: string;
  goal?: string;
  status: string;
  progress: number;
  counts?: ProjectCounts;
  current_task?: { id?: string; title?: string } | null;
  total_tasks?: number;
  updated_at?: number;
  brief?: string;
  workspace?: string;
  tags?: string[];
  color?: string;
  degraded?: boolean;
  archived_at?: number | null;
  pending_approvals?: number;
  agents?: Agent[];
  leases?: Lease[];
}

export interface Agent {
  id: string;
  role: string;
  project_id?: string | null;
  task_id?: string | null;
  unit_id?: string | null;
  status: string;
  model?: string;
  display_name?: string;
  created_at?: number;
  last_seen?: number;
  stats?: Record<string, number>;
  summary?: string | null;
  error?: string | null;
}

export interface Unit {
  work_id: string;
  kind: string;
  label?: string;
  tier?: string;
  project_id?: string | null;
  pid?: number | null;
  host?: string;
  transport?: string;
  rpc_address?: string;
  events_address?: string;
  status: string;
  abilities?: unknown;
  hwinfo?: Record<string, unknown>;
  started_at?: number;
  last_seen?: number;
  requires?: string[];
  wants?: string[];
  [key: string]: unknown;
}

export interface Lease {
  id: string;
  resource: string;
  holder?: string;
  ttl_s?: number;
  renewable?: boolean;
  preemptible?: boolean;
  priority?: number;
  created_at?: number;
  expires_at?: number;
  status?: string;
  metadata?: Record<string, unknown>;
}

export interface Approval {
  id: string;
  principal: string;
  capability: string;
  scope?: Record<string, unknown>;
  risk: string;
  reason?: string;
  preview?: unknown;
  project_id?: string | null;
  task_id?: string | null;
  status: string;
  mode?: string | null;
  grant_id?: string | null;
  created_at?: number;
  expires_at?: number;
  decided_at?: number | null;
  decided_by?: string | null;
  note?: string;
}

export interface Rule {
  id: string;
  effect: string;
  capability: string;
  principal?: string;
  scope?: Record<string, unknown>;
  risk_max?: string;
  expires_at?: number | null;
  uses_left?: number | null;
  note?: string;
  source?: string;
  created_by?: string;
  created_at?: number;
}

export interface SfoEvent {
  seq: number;
  id: string;
  type: string;
  source?: string;
  ts: number;
  data?: Record<string, any>;
}

export interface SysInfo {
  name?: string;
  version?: string;
  host?: string;
  pid?: number;
  started_at?: number;
  transport?: string;
  sys_rpc?: string;
  sys_events?: string;
  web_port?: number;
  last_seq?: number;
  stats?: Record<string, any>;
}

export interface SfoConfig {
  system?: Record<string, any>;
  transport?: Record<string, any>;
  web?: Record<string, any>;
  security?: Record<string, any>;
  llm?: Record<string, any>;
  agents?: Record<string, any>;
  paths?: Record<string, any>;
  autonomy?: Record<string, any>;
  [key: string]: any;
}

export interface StreamState {
  active: boolean;
  text: string;
  /** Provider reasoning of the turn in flight (collapsed side channel). */
  reasoning: string;
  startedAt: number;
  messageId: string | null;
}

export interface ContextState {
  context_used: number | null;
  context_limit: number | null;
  turn: number;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  total_tokens: number | null;
  budget_tokens: number | null;
  source: 'provider' | 'unavailable';
}

export interface SfoState {
  loaded: boolean;
  loading: boolean;
  error: unknown;
  sse: 'connecting' | 'live' | 'reconnecting' | 'offline';
  lastSeq: number;
  sys: SysInfo | null;
  units: Unit[];
  projects: Project[];
  agents: Agent[];
  leases: Lease[];
  approvals: Approval[];
  rules: Rule[];
  events: SfoEvent[];
  chat: ChatMessage[];
  /** Every main-chat topic (active/archived), newest first per group. */
  chatThreads: ChatThread[];
  chatActiveThreadId: string | null;
  context: ContextState | null;
  config: SfoConfig | null;
  stats: Record<string, any>;
  stream: StreamState;
  typing: boolean;
  /** Live tool steps of the turn in flight (`chat.step` events). */
  chatSteps: ChatStep[];
}

/** One tool invocation the assistant made during the current turn. */
export interface ChatStep {
  step: number;
  tool: string;
  ok: boolean;
  summary: string;
}

const initialState: SfoState = {
  loaded: false,
  loading: false,
  error: null,
  sse: 'connecting',
  lastSeq: 0,
  sys: null,
  units: [],
  projects: [],
  agents: [],
  leases: [],
  approvals: [],
  rules: [],
  events: [],
  chat: [],
  chatThreads: [],
  chatActiveThreadId: null,
  context: null,
  config: null,
  stats: {},
  stream: { active: false, text: '', reasoning: '', startedAt: 0, messageId: null },
  typing: false,
  chatSteps: [],
};

export const MAX_EVENTS = 300;

let state: SfoState = initialState;

const listeners = new Set<() => void>();

export function getState(): SfoState {
  return state;
}

export function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

function setState(patch: Partial<SfoState>): void {
  state = { ...state, ...patch };
  for (const listener of [...listeners]) {
    try {
      listener();
    } catch (error) {
      console.error('[store] listener failed', error);
    }
  }
}

/* ------------------------------------------------------------------ */
/* selectors                                                           */
/* ------------------------------------------------------------------ */

export function shallowEqual<T>(a: T, b: T): boolean {
  if (Object.is(a, b)) return true;
  if (typeof a !== 'object' || typeof b !== 'object' || a === null || b === null) return false;
  const aKeys = Object.keys(a as Record<string, unknown>);
  const bKeys = Object.keys(b as Record<string, unknown>);
  if (aKeys.length !== bKeys.length) return false;
  for (const key of aKeys) {
    if (!Object.is((a as Record<string, unknown>)[key], (b as Record<string, unknown>)[key])) return false;
  }
  return true;
}

/** Subscribe a component to a slice of the store. */
export function useStore<T>(selector: (s: SfoState) => T, isEqual: (a: T, b: T) => boolean = Object.is): T {
  const cache = useRef<{ value: T } | null>(null);
  const getSnapshot = useCallback(() => {
    const value = selector(state);
    if (cache.current && isEqual(cache.current.value, value)) return cache.current.value;
    cache.current = { value };
    return value;
  }, [selector, isEqual]);
  return useSyncExternalStore(subscribe, getSnapshot, getSnapshot);
}

/* ------------------------------------------------------------------ */
/* snapshot / refresh                                                  */
/* ------------------------------------------------------------------ */

function sortEvents(events: SfoEvent[]): SfoEvent[] {
  return events
    .filter(Boolean)
    .sort((a, b) => (Number(a.seq) || 0) - (Number(b.seq) || 0));
}

function dedupeEvents(events: SfoEvent[]): SfoEvent[] {
  const byKey = new Map<string, SfoEvent>();
  for (const event of events) {
    if (!event) continue;
    const key = event.id ? `id:${event.id}` : `seq:${event.seq}`;
    byKey.set(key, event);
  }
  return sortEvents([...byKey.values()]).slice(-MAX_EVENTS);
}

export function mergeChat(incoming: ChatMessage[] = [], existing: ChatMessage[] = []): ChatMessage[] {
  const byId = new Map<string, ChatMessage>();
  for (const message of incoming) {
    if (message && message.id) byId.set(message.id, message);
  }
  for (const message of existing) {
    if (message && message.id && !byId.has(message.id)) byId.set(message.id, message);
  }
  return [...byId.values()].sort((a, b) => (a.ts || 0) - (b.ts || 0));
}

/** Replace local state with a fresh `/api/state` snapshot. */
export function applySnapshot(data: Record<string, any>): void {
  if (!data || typeof data !== 'object') return;
  const nextThreads: ChatThread[] = Array.isArray(data.chat_threads)
    ? data.chat_threads as ChatThread[]
    : state.chatThreads;
  const rawActive = typeof data.chat_active_thread_id === 'string'
    && data.chat_active_thread_id ? data.chat_active_thread_id : null;
  const nextActive = rawActive || state.chatActiveThreadId;
  // Switching topics must REPLACE the transcript: merging the new topic's
  // messages over the old one would show two conversations at once.
  const switched = Boolean(state.loaded && state.chatActiveThreadId
    && nextActive && nextActive !== state.chatActiveThreadId);
  if (switched) discardPendingDeltas();
  const events = dedupeEvents([
    ...(Array.isArray(data.events) ? data.events : []),
    ...state.events,
  ]);
  const lastSeq = Math.max(
    Number(state.lastSeq) || 0,
    Number(data.sys?.last_seq) || 0,
    ...events.map((event) => Number(event.seq) || 0),
  );
  setState({
    sys: data.sys || state.sys,
    units: Array.isArray(data.units) ? data.units : [],
    projects: Array.isArray(data.projects) ? data.projects : [],
    agents: Array.isArray(data.agents) ? data.agents : [],
    leases: Array.isArray(data.leases) ? data.leases : [],
    approvals: Array.isArray(data.approvals) ? data.approvals : [],
    rules: Array.isArray(data.rules) ? data.rules : [],
    config: data.config || state.config,
    stats: data.stats || {},
    chat: switched
      ? (Array.isArray(data.chat) ? data.chat as ChatMessage[] : [])
      : mergeChat(Array.isArray(data.chat) ? data.chat : [], state.chat),
    chatThreads: nextThreads,
    chatActiveThreadId: nextActive,
    ...(switched ? {
      stream: { active: false, text: '', reasoning: '', startedAt: 0, messageId: null },
      typing: false,
      chatSteps: [],
    } : {}),
    context: data.context && typeof data.context === 'object'
      ? data.context as ContextState
      : state.context,
    events,
    lastSeq,
    loaded: true,
    loading: false,
    error: null,
  });
}

export function applyConfig(config: SfoConfig | null): void {
  if (!config) return;
  setState({ config });
}

let refreshTimer: number | null = null;
let refreshInFlight: Promise<unknown> | null = null;
let refreshQueued = false;

/** Fetch `/api/state` and merge it.  Concurrent calls share one request. */
export function loadState({ quiet = false }: { quiet?: boolean } = {}): Promise<unknown> {
  if (refreshInFlight) return refreshInFlight;
  if (!state.loaded) setState({ loading: true });
  refreshInFlight = (async () => {
    try {
      const data = await api.getState();
      applySnapshot(data as Record<string, any>);
      return data;
    } finally {
      refreshInFlight = null;
      if (refreshQueued) {
        refreshQueued = false;
        scheduleRefresh(220);
      }
    }
  })();
  const pending = refreshInFlight;
  return pending.catch((error) => {
    setState({ loading: false, error });
    if (!quiet) throw error;
    return null;
  });
}

/** Debounced snapshot refresh after structural events. */
export function scheduleRefresh(delay = 300): void {
  if (refreshTimer) window.clearTimeout(refreshTimer);
  refreshTimer = window.setTimeout(() => {
    refreshTimer = null;
    if (refreshInFlight) {
      refreshQueued = true;
      return;
    }
    loadState({ quiet: true }).catch((error) => {
      console.warn('[store] background state refresh failed', error);
    });
  }, delay);
}

/* ------------------------------------------------------------------ */
/* chat helpers                                                        */
/* ------------------------------------------------------------------ */

export function appendChat(message: ChatMessage): boolean {
  if (!message || !message.id) return false;
  if (state.chat.some((item) => item.id === message.id)) return false;
  const chat = [...state.chat, message].sort((a, b) => (a.ts || 0) - (b.ts || 0));
  setState({ chat });
  return true;
}

export function addLocalChat(message: ChatMessage): boolean {
  return appendChat(message);
}

export function removeChatMessage(id: string): void {
  setState({ chat: state.chat.filter((message) => message.id !== id) });
}

export function resetStream(): void {
  discardPendingDeltas();
  setState({
    stream: { active: false, text: '', reasoning: '', startedAt: 0, messageId: null },
    typing: false,
    chatSteps: [],
  });
}

function discardPendingDeltas(): void {
  if (deltaTimer !== null) {
    window.clearTimeout(deltaTimer);
    deltaTimer = null;
  }
  deltaPending = '';
  reasoningPending = '';
  deltaMessageId = null;
  deltaStartedAt = 0;
}

/* ------------------------------------------------------------------ */
/* streaming coalescing                                                */
/* ------------------------------------------------------------------ */

/** Tokens arrive at tens per second; one render per token wedges the tab. */
const DELTA_FLUSH_MS = 70;
/** Kept for the live timeline only; the durable list is in the message meta. */
const MAX_CHAT_STEPS = 40;

let deltaPending = '';
let reasoningPending = '';
let deltaMessageId: string | null = null;
let deltaStartedAt = 0;
let deltaTimer: number | null = null;

function flushDeltas(): void {
  deltaTimer = null;
  const text = deltaPending;
  const reasoning = reasoningPending;
  if (!text && !reasoning) return;
  deltaPending = '';
  reasoningPending = '';
  const active = state.stream.active;
  setState({
    typing: false,
    stream: {
      active: true,
      startedAt: active ? state.stream.startedAt : (deltaStartedAt || Date.now()),
      text: (active ? state.stream.text : '') + text,
      reasoning: (active ? state.stream.reasoning : '') + reasoning,
      messageId: active ? state.stream.messageId : deltaMessageId,
    },
  });
}

function queueDelta(text: string, messageId: string | null,
                    channel: 'text' | 'reasoning' = 'text'): void {
  if (!text) return;
  if (!deltaPending && !reasoningPending) deltaStartedAt = Date.now();
  if (channel === 'reasoning') reasoningPending += text;
  else deltaPending += text;
  if (messageId && deltaMessageId === null) deltaMessageId = messageId;
  if (deltaTimer === null) deltaTimer = window.setTimeout(flushDeltas, DELTA_FLUSH_MS);
}

export function clearChatSteps(): void {
  if (state.chatSteps.length) setState({ chatSteps: [] });
}

/* ------------------------------------------------------------------ */
/* SSE reducer                                                         */
/* ------------------------------------------------------------------ */

const STRUCTURAL = new Set(['project', 'task', 'agent', 'unit', 'approval', 'rule', 'tool', 'failure', 'sys']);

/** Fold one EventRecord into local state. */
export function applyEvent(event: SfoEvent): void {
  if (!event || typeof event !== 'object') return;
  const seq = Number(event.seq) || 0;
  if (seq && seq <= state.lastSeq) return; // reconnect/replay dedupe

  const type = String(event.type || '');
  const data = event.data || {};
  const [head] = type.split('.');
  const eventThread = typeof data.thread_id === 'string' ? data.thread_id : '';
  // Events without a topic id are legacy/local and belong to the active topic;
  // an event for a background topic must never leak into the visible stream.
  const forActive = !eventThread || !state.chatActiveThreadId
    || eventThread === state.chatActiveThreadId;

  if (type === 'chat.message') {
    const message = data as ChatMessage;
    if (forActive && message && message.id) {
      const added = appendChat(message);
      if (message.role === 'assistant') {
        resetStream();
      } else if (!added) {
        /* already present */
      }
    }
    setState({ events: dedupeEvents([...state.events, event]), lastSeq: seq || state.lastSeq });
    return;
  }

  if (type === 'chat.delta') {
    if (!forActive) {
      setState({ lastSeq: seq || state.lastSeq });
      return;
    }
    if (data.typing) {
      // Main-chat token deltas are ephemeral: the transcript reads the stream
      // slice, and the event ticker/audit screens filter them out.  Appending
      // each token to `events` rebuilt the 300-row array and re-rendered the
      // WorkPanel at token rate for no visible gain.
      setState({ typing: true, lastSeq: seq || state.lastSeq });
      return;
    }
    if (data.delta) {
      queueDelta(String(data.delta),
                 (data.message_id || data.id || null) as string | null,
                 data.role === 'reasoning' ? 'reasoning' : 'text');
      setState({ lastSeq: seq || state.lastSeq });
      return;
    }
    setState({ lastSeq: seq || state.lastSeq });
    return;
  }

  if (type === 'chat.step') {
    const step = {
      step: Number(data.step) || 0,
      tool: String(data.tool || ''),
      ok: data.ok !== false,
      summary: String(data.summary || ''),
    };
    setState({
      ...(forActive
        ? { chatSteps: [...state.chatSteps, step].slice(-MAX_CHAT_STEPS) }
        : {}),
      events: dedupeEvents([...state.events, event]),
      lastSeq: seq || state.lastSeq,
    });
    return;
  }

  if (type === 'chat.typing') {
    setState({
      ...(forActive ? { typing: Boolean(data.typing ?? true) } : {}),
      lastSeq: seq || state.lastSeq,
    });
    return;
  }

  if (type === 'chat.threads') {
    const threads = Array.isArray(data.threads)
      ? data.threads as ChatThread[] : state.chatThreads;
    const nextActive = typeof data.active_thread_id === 'string'
      && data.active_thread_id ? data.active_thread_id : state.chatActiveThreadId;
    const switched = Boolean(state.chatActiveThreadId && nextActive
      && nextActive !== state.chatActiveThreadId);
    if (switched) discardPendingDeltas();
    setState({
      chatThreads: threads,
      chatActiveThreadId: nextActive,
      lastSeq: seq || state.lastSeq,
      // Another tab switched topics: drop the old transcript at once, then
      // fetch the new topic's messages instead of showing them under the new
      // title for a frame.
      ...(switched ? {
        chat: [],
        stream: { active: false, text: '', reasoning: '', startedAt: 0, messageId: null },
        typing: false,
        chatSteps: [],
      } : {}),
    });
    if (switched) scheduleRefresh(0);
    return;
  }

  setState({ events: dedupeEvents([...state.events, event]), lastSeq: seq || state.lastSeq });
  if (STRUCTURAL.has(head)) scheduleRefresh(head === 'sys' ? 400 : 300);
}

/* ------------------------------------------------------------------ */
/* SSE client                                                          */
/* ------------------------------------------------------------------ */

let source: EventSource | null = null;
let reconnectTimer: number | null = null;
let attempts = 0;
let everConnected = false;

function setSse(status: SfoState['sse']): void {
  if (state.sse === status) return;
  setState({ sse: status });
}

function scheduleReconnect(): void {
  if (reconnectTimer) window.clearTimeout(reconnectTimer);
  const delay = Math.min(900 * 2 ** attempts, 8000);
  attempts += 1;
  reconnectTimer = window.setTimeout(() => {
    reconnectTimer = null;
    connectSSE();
  }, delay);
}

/** Open the SSE stream from the current lastSeq.  Safe to call repeatedly. */
export function connectSSE(): void {
  if (source) {
    source.close();
    source = null;
  }
  setSse(attempts > 0 ? 'reconnecting' : 'connecting');
  // Same-origin EventSource: the browser attaches the HttpOnly `sfo_session`
  // cookie automatically.  Never append the launch token to this URL.
  const url = `/api/events/stream?since=${encodeURIComponent(String(state.lastSeq || 0))}`;
  let stream: EventSource;
  try {
    stream = new EventSource(url);
  } catch (error) {
    console.warn('[store] EventSource unavailable', error);
    setSse('offline');
    scheduleReconnect();
    return;
  }
  source = stream;

  stream.addEventListener('open', () => {
    if (source !== stream) return;
    const reconnected = everConnected;
    everConnected = true;
    attempts = 0;
    setSse('live');
    if (reconnected) {
      // Ephemeral deltas are not replayed.  A draft left over from the old
      // connection can never complete, so drop it and let the next snapshot
      // (or the final chat.message) render the durable message exactly once.
      if (state.stream.active) resetStream();
      scheduleRefresh(60);
    }
  });

  stream.addEventListener('message', (messageEvent) => {
    if (source !== stream) return;
    if (!messageEvent.data) return;
    let event: SfoEvent;
    try {
      event = JSON.parse(messageEvent.data) as SfoEvent;
    } catch (error) {
      console.warn('[store] bad SSE frame', error);
      return;
    }
    applyEvent(event);
  });

  stream.addEventListener('error', () => {
    if (source !== stream) return;
    stream.close();
    source = null;
    setSse('reconnecting');
    scheduleReconnect();
  });
}

export function disconnectSSE(): void {
  if (source) source.close();
  source = null;
  if (reconnectTimer) window.clearTimeout(reconnectTimer);
  reconnectTimer = null;
  setSse('offline');
}

/** Boot the console: snapshot first, then the live stream. */
export function bootStore(): Promise<unknown> {
  const ready = loadState().catch(() => null);
  connectSSE();
  return ready;
}
