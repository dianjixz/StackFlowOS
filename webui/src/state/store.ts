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
import { t } from '../i18n';
import { toast } from '../ui/toast';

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

/** `GET /api/chat?limit=200&thread_id=...` payload. */
export interface ChatHistoryPayload {
  messages?: ChatMessage[];
  busy?: boolean;
  thread_id?: string;
  thread?: ChatThread;
}

export interface ChatHistoryResult {
  accepted: boolean;
  busy: boolean;
  messages: ChatMessage[];
  threadId: string | null;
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

/** One expired approval escalation (`GET /api/approvals.timeouts` or SSE). */
export interface ApprovalTimeout {
  request_id: string;
  principal: string;
  capability: string;
  risk: string;
  project_id: string | null;
  task_id: string | null;
  expired_at: number;
  source: string;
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
  /** Recent approval timeouts (newest first), from API and SSE events. */
  approvalTimeouts: ApprovalTimeout[];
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
  approvalTimeouts: [],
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
export const MAX_APPROVAL_TIMEOUTS = 20;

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

/**
 * Merge a `GET /api/chat` history page into the visible transcript.
 *
 * Only the response for the topic that is still active is accepted: a slow
 * reply for the previous topic must not overwrite the new one.  The page is
 * merged by message id instead of replacing the list, so messages that
 * arrived over SSE while the request was in flight survive; the caller gets
 * the server's `busy` value so a reload mid-turn still shows Stop.
 */
export function applyChatHistory(
  payload: ChatHistoryPayload | null | undefined,
  requestedThreadId?: string | null,
): ChatHistoryResult {
  const requested = requestedThreadId ? String(requestedThreadId) : null;
  const active = state.chatActiveThreadId;
  const rejected: ChatHistoryResult = {
    accepted: false,
    busy: Boolean(payload && payload.busy),
    messages: state.chat,
    threadId: active,
  };
  if (!payload || typeof payload !== 'object') return rejected;
  if (requested !== active) return rejected;
  const responseThread = typeof payload.thread_id === 'string' && payload.thread_id
    ? payload.thread_id : null;
  if (responseThread && responseThread !== active) return rejected;
  if (!active && responseThread) return rejected;
  const incoming = Array.isArray(payload.messages) ? payload.messages : [];
  const messages = mergeChat(incoming, state.chat);
  setState({ chat: messages });
  return {
    accepted: true,
    busy: Boolean(payload.busy),
    messages,
    threadId: active,
  };
}

function cleanText(value: unknown): string {
  return value === undefined || value === null ? '' : String(value).trim();
}

/** Normalise one timeout row from `GET /api/approvals.timeouts`. */
export function normalizeApprovalTimeout(raw: unknown): ApprovalTimeout | null {
  if (!raw || typeof raw !== 'object') return null;
  const row = raw as Record<string, unknown>;
  const requestId = cleanText(row.request_id ?? row.id);
  const principal = cleanText(row.principal);
  const capability = cleanText(row.capability);
  if (!requestId && !principal && !capability) return null;
  const expiredAt = Number(row.expired_at ?? row.expires_at ?? row.ts ?? 0) || 0;
  return {
    request_id: requestId || `timeout-${expiredAt}-${principal}-${capability}`,
    principal,
    capability,
    risk: cleanText(row.risk),
    project_id: cleanText(row.project_id) || null,
    task_id: cleanText(row.task_id) || null,
    expired_at: expiredAt,
    source: cleanText(row.source),
  };
}

/** Build a timeout record from an `approval.timeout` SSE event. */
export function approvalTimeoutFromEvent(event: SfoEvent): ApprovalTimeout | null {
  const data = (event.data || {}) as Record<string, unknown>;
  const escalation = data.escalation && typeof data.escalation === 'object'
    ? data.escalation as Record<string, unknown> : {};
  const eventProject = (event as SfoEvent & { project_id?: unknown }).project_id;
  return normalizeApprovalTimeout({
    request_id: data.request_id ?? escalation.request_id ?? event.id ?? `seq-${event.seq}`,
    principal: data.principal ?? escalation.principal ?? '',
    capability: data.capability ?? escalation.capability ?? '',
    risk: data.risk ?? escalation.risk ?? '',
    project_id: data.project_id ?? escalation.project_id ?? eventProject ?? null,
    task_id: data.task_id ?? escalation.task_id ?? null,
    expired_at: escalation.expired_at ?? data.expired_at ?? event.ts,
    source: escalation.source ?? data.source ?? 'event',
  });
}

export function approvalTimeoutKey(entry: ApprovalTimeout): string {
  return entry.request_id || `${entry.expired_at}:${entry.principal}:${entry.capability}`;
}

/** Request ids the operator closed; API refreshes must not reopen them. */
const dismissedTimeoutKeys = new Set<string>();

/** Keep the most recent timeouts, newest first, deduplicated by request id. */
export function mergeApprovalTimeouts(
  incoming: ApprovalTimeout[] = [],
  existing: ApprovalTimeout[] = [],
): ApprovalTimeout[] {
  const byKey = new Map<string, ApprovalTimeout>();
  for (const entry of existing) {
    if (entry) byKey.set(approvalTimeoutKey(entry), entry);
  }
  for (const entry of incoming) {
    if (!entry) continue;
    const key = approvalTimeoutKey(entry);
    const previous = byKey.get(key);
    byKey.set(key, previous ? { ...previous, ...entry } : entry);
  }
  return [...byKey.values()]
    .sort((a, b) => (Number(b.expired_at) || 0) - (Number(a.expired_at) || 0))
    .slice(0, MAX_APPROVAL_TIMEOUTS);
}

/** Merge `GET /api/approvals` timeout rows into the recent-timeout state. */
export function applyApprovalTimeouts(raw: unknown[]): void {
  if (!Array.isArray(raw)) return;
  const entries: ApprovalTimeout[] = [];
  for (const item of raw) {
    const entry = normalizeApprovalTimeout(item);
    if (!entry || dismissedTimeoutKeys.has(approvalTimeoutKey(entry))) continue;
    entries.push(entry);
  }
  if (!entries.length) return;
  setState({ approvalTimeouts: mergeApprovalTimeouts(entries, state.approvalTimeouts) });
}

/** Close the timeout notice (all entries, or only the given keys). */
export function dismissApprovalTimeouts(keys?: string[]): void {
  if (!keys || !keys.length) {
    for (const entry of state.approvalTimeouts) {
      dismissedTimeoutKeys.add(approvalTimeoutKey(entry));
    }
    if (state.approvalTimeouts.length) setState({ approvalTimeouts: [] });
    return;
  }
  const drop = new Set(keys);
  for (const key of drop) dismissedTimeoutKeys.add(key);
  const next = state.approvalTimeouts.filter((entry) => !drop.has(approvalTimeoutKey(entry)));
  if (next.length !== state.approvalTimeouts.length) setState({ approvalTimeouts: next });
}

/** Replace local state with a fresh `/api/state` snapshot. */
export function applySnapshot(data: Record<string, any>): void {
  if (!data || typeof data !== 'object') return;
  const firstLoad = !state.loaded;
  const nextThreads: ChatThread[] = Array.isArray(data.chat_threads)
    ? data.chat_threads as ChatThread[]
    : state.chatThreads;
  const rawActive = typeof data.chat_active_thread_id === 'string'
    && data.chat_active_thread_id ? data.chat_active_thread_id : null;
  // An explicit `null`/empty `chat_active_thread_id` means "no active topic";
  // only a snapshot that omits the field keeps the previous selection.
  const nextActive = Object.prototype.hasOwnProperty.call(data, 'chat_active_thread_id')
    ? rawActive
    : state.chatActiveThreadId;
  // The first snapshot replaces whatever pre-load state existed (and clears
  // any stream/typing left over from a replay); switching topics must also
  // REPLACE the transcript: merging the new topic's messages over the old
  // one would show two conversations at once.  A switch from no active topic
  // (null -> id) counts too.
  const switched = firstLoad || nextActive !== state.chatActiveThreadId;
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
  // The boot snapshot must land before any chat state is derived from the
  // replay window: an SSE backlog carries background topics' deltas and
  // messages, and without an active topic id they would be taken as the
  // visible transcript and leave the UI permanently busy.
  if (!state.loaded && type.startsWith('chat.')) return;
  const [head] = type.split('.');
  const eventThread = typeof data.thread_id === 'string' ? data.thread_id : '';
  // Events without a topic id are legacy/local and belong to the active topic;
  // a thread-scoped event must match the active topic, and while no topic is
  // active yet it can never be treated as the visible conversation.
  const forActive = eventThread
    ? Boolean(state.chatActiveThreadId) && eventThread === state.chatActiveThreadId
    : true;

  if (type === 'approval.timeout') {
    const entry = approvalTimeoutFromEvent(event);
    const key = entry ? approvalTimeoutKey(entry) : '';
    const dismissed = Boolean(entry && key && dismissedTimeoutKeys.has(key));
    const alreadyKnown = Boolean(entry && key
      && (dismissed
        || state.approvalTimeouts.some((item) => approvalTimeoutKey(item) === key)));
    setState({
      ...(entry && !dismissed
        ? { approvalTimeouts: mergeApprovalTimeouts([entry], state.approvalTimeouts) }
        : {}),
      events: dedupeEvents([...state.events, event]),
      lastSeq: seq || state.lastSeq,
    });
    if (entry && !alreadyKnown) {
      toast(t('approvals.timeout.toast', {
        principal: entry.principal || '—',
        capability: entry.capability || '—',
      }), 'error', 9000);
    }
    scheduleRefresh(300);
    return;
  }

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
    const nextActive = Object.prototype.hasOwnProperty.call(data, 'active_thread_id')
      ? (typeof data.active_thread_id === 'string' && data.active_thread_id
        ? data.active_thread_id : null)
      : state.chatActiveThreadId;
    // Also treat null -> first id as a switch: a pending stream from before
    // the snapshot must not bleed into the newly active topic.
    const switched = nextActive !== state.chatActiveThreadId;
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

let bootPromise: Promise<unknown> | null = null;

/**
 * Boot the console: wait for the `/api/state` snapshot, then open the live
 * stream from that snapshot's cursor.
 *
 * Opening SSE first used to replay the in-memory tail — including a
 * background topic's deltas — against an empty active-topic id, which leaked
 * the background reply into the visible bubble and left the UI busy forever.
 * If the snapshot fails we still open SSE as a fallback; the store drops chat
 * events until a snapshot lands, and retrying `bootStore()` reconnects from
 * the new snapshot cursor.
 */
export function bootStore(): Promise<unknown> {
  if (bootPromise) return bootPromise;
  bootPromise = (async () => {
    let snapshot: unknown = null;
    try {
      snapshot = await loadState();
    } catch {
      snapshot = null;
    }
    connectSSE();
    return snapshot;
  })().finally(() => {
    bootPromise = null;
  });
  return bootPromise;
}
