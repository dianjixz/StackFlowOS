/**
 * usePiSession.ts — one project's pi session: thread, live draft, commands.
 *
 * Same reliability model as `useAgentChat`: the authoritative thread comes from
 * `GET /api/pi/thread`; live updates are folded from the store's `events`
 * array (`pi.*`, filtered by `project_id`), and `pi.settled` triggers a
 * reconcile fetch so a dropped delta can only be late, never lost.
 *
 * The hook never assumes pi is reachable: a 404 marks the feature unsupported,
 * a 409 means `pi.enabled` is off, a 503 means the executable is missing.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { ApiError, isUnsupported, request } from '../../api/client';
import { useStore, type SfoEvent, type SfoState } from '../../state/store';
import { toastError } from '../../ui/toast';
import {
  consumePiEvents,
  createCoalescedRefresh,
  createPiEventCursor,
  drainPiEvents,
} from './eventWindow.mjs';
import {
  emptyDraft,
  foldEvent,
  normalizeMessages,
  normalizeModels,
  uiRequestOf,
  type PiDraft,
  type PiMessage,
  type PiModelOption,
  type PiStatus,
  type PiUiRequest,
} from './types';

const selEvents = (s: SfoState): SfoEvent[] => s.events;
const selSse = (s: SfoState): SfoState['sse'] => s.sse;

const qs = (projectId: string): string => `?project_id=${encodeURIComponent(projectId)}`;

/** Coalescing window for live `pi.*` deltas (see the fold effect). */
const DELTA_FLUSH_MS = 90;
/** Flush early when this many deltas pile up (a burst must not be delayed). */
const MAX_PENDING_EVENTS = 400;
/** One trailing reconcile per burst of `pi.settled` events. */
const SETTLE_REFRESH_MS = 150;

interface PiResponse<T = Record<string, unknown>> {
  project_id: string;
  command?: string;
  data?: T;
}

export interface PiSessionApi {
  loading: boolean;
  error: string;
  unsupported: boolean;
  disabled: boolean;
  /** `pi.enabled` is on but the executable is missing (HTTP 503). */
  cliMissing: boolean;
  /** A `new_session` command is in flight. */
  resetting: boolean;
  messages: PiMessage[];
  draft: PiDraft;
  busy: boolean;
  sending: boolean;
  session: Record<string, unknown>;
  models: PiModelOption[];
  uiRequests: PiUiRequest[];
  status: PiStatus | null;
  sse: string;
  refresh: () => Promise<void>;
  send: (text: string) => Promise<void>;
  abort: () => Promise<void>;
  compact: () => Promise<void>;
  stopProcess: () => Promise<void>;
  newSession: () => Promise<void>;
  setModel: (model: PiModelOption) => Promise<void>;
  respond: (request: PiUiRequest, answer: Record<string, unknown>) => Promise<void>;
}

export function usePiSession(projectId: string): PiSessionApi {
  const events = useStore(selEvents);
  const sse = useStore(selSse);

  const [messages, setMessages] = useState<PiMessage[]>([]);
  const [draft, setDraft] = useState<PiDraft>(emptyDraft);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState('');
  const [disabled, setDisabled] = useState(false);
  const [unsupported, setUnsupported] = useState(false);
  const [cliMissing, setCliMissing] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [session, setSession] = useState<Record<string, unknown>>({});
  const [models, setModels] = useState<PiModelOption[]>([]);
  const [uiRequests, setUiRequests] = useState<PiUiRequest[]>([]);
  const [status, setStatus] = useState<PiStatus | null>(null);
  const eventCursor = useRef(createPiEventCursor());
  // Always-current mirror of the store's event tail for command handlers
  // (`newSession` drains it to fence off events from the previous session).
  const eventsRef = useRef<SfoEvent[]>(events);
  eventsRef.current = events;
  // Buffered pi.* events, flushed on a timer instead of one render per delta.
  const pending = useRef<SfoEvent[]>([]);
  const flushTimer = useRef<number | null>(null);
  const activeProject = useRef(projectId);
  const fullRefreshInFlight = useRef<{
    projectId: string;
    epoch: number;
    promise: Promise<void>;
  } | null>(null);
  const coreRefresher = useRef<ReturnType<typeof createCoalescedRefresh> | null>(null);
  // Bumped by `newSession`; responses and events from an older session are
  // dropped instead of overwriting the fresh thread.
  const sessionEpoch = useRef(0);
  const newSessionInFlight = useRef(false);

  const refresh = useCallback(async (): Promise<void> => {
    const requestedProject = projectId;
    if (!requestedProject) return;
    const epoch = sessionEpoch.current;
    const existing = fullRefreshInFlight.current;
    if (existing?.projectId === requestedProject && existing.epoch === epoch) return existing.promise;
    const promise = (async (): Promise<void> => {
      try {
        // `/api/pi/state` is the request that acquires/spawns the pi process.
        // `/api/pi/status` must not race it in the same Promise.all: on the
        // first open the process table could still be empty, so the sidebar
        // claimed "not started yet" even though the child was already alive.
        const [state, thread, modelList] = await Promise.all([
          request<PiResponse>(`/api/pi/state${qs(requestedProject)}`),
          request<PiResponse<{ messages?: unknown }>>(`/api/pi/thread${qs(requestedProject)}`),
          request<PiResponse<{ models?: unknown }>>(`/api/pi/models${qs(requestedProject)}`),
        ]);
        // Only after the state/thread/models batch resolved is the runtime
        // guaranteed to have (or to have tried to) spawn the process.
        const runtime = await request<PiStatus>('/api/pi/status');
        if (activeProject.current !== requestedProject || sessionEpoch.current !== epoch) return;
        const stateData = (state.data || {}) as Record<string, unknown>;
        setSession(stateData);
        setMessages(normalizeMessages(thread.data?.messages));
        setModels(normalizeModels(modelList.data?.models));
        setBusy(Boolean(stateData.isStreaming));
        setStatus(runtime);
        setDisabled(false);
        setUnsupported(false);
        setCliMissing(false);
        setError('');
      } catch (err) {
        if (activeProject.current !== requestedProject || sessionEpoch.current !== epoch) return;
        if (isUnsupported(err)) {
          setUnsupported(true);
        } else if (err instanceof ApiError && err.status === 409) {
          setDisabled(true);
        } else if (err instanceof ApiError && err.status === 503) {
          setCliMissing(true);
          setError(err instanceof Error ? err.message : String(err));
        } else {
          setError(err instanceof Error ? err.message : String(err));
        }
      } finally {
        if (activeProject.current === requestedProject && sessionEpoch.current === epoch) {
          setLoading(false);
        }
      }
    })();
    fullRefreshInFlight.current = { projectId: requestedProject, epoch, promise };
    try {
      await promise;
    } finally {
      if (fullRefreshInFlight.current?.promise === promise) {
        fullRefreshInFlight.current = null;
      }
    }
  }, [projectId]);

  const refreshCore = useCallback(async (): Promise<void> => {
    const requestedProject = projectId;
    if (!requestedProject) return;
    const epoch = sessionEpoch.current;
    try {
      const [state, thread] = await Promise.all([
        request<PiResponse>(`/api/pi/state${qs(requestedProject)}`),
        request<PiResponse<{ messages?: unknown }>>(`/api/pi/thread${qs(requestedProject)}`),
      ]);
      if (activeProject.current !== requestedProject || sessionEpoch.current !== epoch) return;
      const stateData = (state.data || {}) as Record<string, unknown>;
      setSession(stateData);
      setMessages(normalizeMessages(thread.data?.messages));
      setBusy(Boolean(stateData.isStreaming));
      setDisabled(false);
      setUnsupported(false);
      setCliMissing(false);
      setError('');
    } catch (err) {
      if (activeProject.current !== requestedProject || sessionEpoch.current !== epoch) return;
      if (isUnsupported(err)) {
        setUnsupported(true);
      } else if (err instanceof ApiError && err.status === 409) {
        setDisabled(true);
      } else if (err instanceof ApiError && err.status === 503) {
        setCliMissing(true);
        setError(err instanceof Error ? err.message : String(err));
      } else {
        setError(err instanceof Error ? err.message : String(err));
      }
    }
  }, [projectId]);

  const flush = useCallback((): void => {
    const batch = pending.current;
    pending.current = [];
    if (!batch.length) return;
    setDraft((prev) => batch.reduce((acc, event) => foldEvent(acc, event), prev));

    const incoming = batch
      .map((event) => uiRequestOf(event))
      .filter((item): item is PiUiRequest => item !== null);
    if (incoming.length) {
      setUiRequests((prev) => {
        const ids = new Set(incoming.map((item) => item.requestId));
        return [...prev.filter((item) => !ids.has(item.requestId)), ...incoming];
      });
    }

    if (batch.some((event) => event.type === 'pi.run.start')) setBusy(true);
    if (batch.some((event) => event.type === 'pi.settled')) {
      setBusy(false);
      setDraft(emptyDraft());
      // A settled burst is one reconciliation opportunity, not N refreshes.
      // The coordinator also makes overlapping runs single-flight.
      coreRefresher.current?.schedule();
    }
  }, []);

  // Reset and load when the project changes.
  useEffect(() => {
    activeProject.current = projectId;
    fullRefreshInFlight.current = null;
    eventCursor.current = createPiEventCursor();
    pending.current = [];
    coreRefresher.current?.cancel();
    coreRefresher.current = createCoalescedRefresh(refreshCore, {
      delay: SETTLE_REFRESH_MS,
    });
    if (flushTimer.current !== null) {
      window.clearTimeout(flushTimer.current);
      flushTimer.current = null;
    }
    setMessages([]);
    setDraft(emptyDraft());
    setSession({});
    setUiRequests([]);
    setError('');
    setDisabled(false);
    setUnsupported(false);
    setCliMissing(false);
    setResetting(false);
    newSessionInFlight.current = false;
    setLoading(true);
    void refresh();
    return () => {
      coreRefresher.current?.cancel();
      coreRefresher.current = null;
      if (flushTimer.current !== null) {
        window.clearTimeout(flushTimer.current);
        flushTimer.current = null;
      }
    };
  }, [projectId, refresh, refreshCore]);

  // Fold live events.  `pi.settled` reconciles and closes the draft turn.
  //
  // pi streams thinking/text/tool deltas at tens of events per second.  Folding
  // every one straight into state re-rendered the whole screen (a long thread is
  // thousands of nodes) per delta, which drove React into "Maximum update depth
  // exceeded" and wedged the tab.  Deltas are buffered here and flushed at most
  // every `DELTA_FLUSH_MS`; a settle flushes immediately so the final message is
  // never late.
  useEffect(() => {
    if (!projectId) return;
    const fresh = consumePiEvents(
      events, projectId, eventCursor.current,
    ) as SfoEvent[];
    if (!fresh.length) return;

    pending.current.push(...fresh);
    const settled = fresh.some((event) => event.type === 'pi.settled');
    if (settled || pending.current.length >= MAX_PENDING_EVENTS) {
      if (flushTimer.current !== null) {
        window.clearTimeout(flushTimer.current);
        flushTimer.current = null;
      }
      flush();
      return;
    }
    if (flushTimer.current === null) {
      flushTimer.current = window.setTimeout(() => {
        flushTimer.current = null;
        flush();
      }, DELTA_FLUSH_MS);
    }
  }, [events, projectId, flush]);

  const command = useCallback(async (payload: Record<string, unknown>): Promise<PiResponse> => {
    return request<PiResponse>('/api/pi/command', {
      method: 'POST',
      body: { project_id: projectId, command: payload },
    });
  }, [projectId]);

  const send = useCallback(async (text: string): Promise<void> => {
    const message = text.trim();
    if (!message || !projectId) return;
    setSending(true);
    try {
      const payload: Record<string, unknown> = { type: 'prompt', message };
      if (busy) payload.streamingBehavior = 'steer';
      const response = await command(payload);
      const disposition = String((response.data as Record<string, unknown> | undefined)?.disposition || '');
      if (!busy && disposition !== 'handled') {
        setBusy(true);
        setDraft(emptyDraft());
      }
      setMessages((prev) => [...prev, {
        id: `local-${Date.now()}`,
        role: 'user',
        text: message,
        thinking: '',
        ts: Date.now(),
        tools: [],
      }]);
    } catch (err) {
      toastError(err);
    } finally {
      setSending(false);
    }
  }, [busy, command, projectId]);

  const simpleCommand = useCallback(async (type: string): Promise<void> => {
    try {
      await command({ type });
    } catch (err) {
      toastError(err);
    }
  }, [command]);

  const abort = useCallback(async () => {
    try {
      await command({ type: 'abort' });
      setBusy(false);
    } catch (err) {
      // Keep the busy flag when abort is refused/failed: the run is still live.
      toastError(err);
    }
  }, [command]);

  const compact = useCallback(async () => {
    await simpleCommand('compact');
    await refresh();
  }, [simpleCommand, refresh]);

  const newSession = useCallback(async () => {
    if (!projectId || newSessionInFlight.current) return;
    const requestedProject = projectId;
    newSessionInFlight.current = true;
    setResetting(true);
    try {
      await command({ type: 'new_session' });
      if (activeProject.current !== requestedProject) return;
      // The reset was accepted: everything still in flight belongs to the old
      // session.  Bump the epoch so late refreshes and settle reconciles are
      // dropped, then drop buffered deltas and already-stored events so the old
      // turn can never replay into the fresh session.
      sessionEpoch.current += 1;
      fullRefreshInFlight.current = null;
      coreRefresher.current?.cancel();
      // A settle reconcile may already be in flight for the old session; the
      // coordinator is single-flight, so detach it and start a fresh one.
      coreRefresher.current = createCoalescedRefresh(refreshCore, {
        delay: SETTLE_REFRESH_MS,
      });
      pending.current = [];
      if (flushTimer.current !== null) {
        window.clearTimeout(flushTimer.current);
        flushTimer.current = null;
      }
      drainPiEvents(eventsRef.current, projectId, eventCursor.current);
      setMessages([]);
      setDraft(emptyDraft());
      setUiRequests([]);
      setBusy(false);
      setError('');
      await refresh();
    } catch (err) {
      toastError(err);
    } finally {
      newSessionInFlight.current = false;
      if (activeProject.current === requestedProject) setResetting(false);
    }
  }, [command, projectId, refresh, refreshCore]);

  const stopProcess = useCallback(async () => {
    try {
      await request('/api/pi/stop', { method: 'POST', body: { project_id: projectId } });
    } catch (err) {
      toastError(err);
    }
    await refresh();
  }, [projectId, refresh]);

  const setModel = useCallback(async (model: PiModelOption) => {
    try {
      await command({ type: 'set_model', provider: model.provider, modelId: model.id });
    } catch (err) {
      toastError(err);
    }
    await refresh();
  }, [command, refresh]);

  const respond = useCallback(async (pending: PiUiRequest, answer: Record<string, unknown>) => {
    try {
      await request('/api/pi/ui/respond', {
        method: 'POST',
        body: { project_id: projectId, request_id: pending.requestId, ...answer },
      });
      setUiRequests((prev) => prev.filter((item) => item.requestId !== pending.requestId));
    } catch (err) {
      toastError(err);
    }
  }, [projectId]);

  return {
    loading, error, unsupported, disabled, cliMissing, resetting, messages, draft, busy, sending,
    session, models, uiRequests, status, sse,
    refresh, send, abort, compact, stopProcess, newSession, setModel, respond,
  };
}
