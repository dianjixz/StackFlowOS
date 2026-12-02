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
  const [session, setSession] = useState<Record<string, unknown>>({});
  const [models, setModels] = useState<PiModelOption[]>([]);
  const [uiRequests, setUiRequests] = useState<PiUiRequest[]>([]);
  const [status, setStatus] = useState<PiStatus | null>(null);
  const eventCursor = useRef(createPiEventCursor());
  // Buffered pi.* events, flushed on a timer instead of one render per delta.
  const pending = useRef<SfoEvent[]>([]);
  const flushTimer = useRef<number | null>(null);
  const activeProject = useRef(projectId);
  const fullRefreshInFlight = useRef<{
    projectId: string;
    promise: Promise<void>;
  } | null>(null);
  const coreRefresher = useRef<ReturnType<typeof createCoalescedRefresh> | null>(null);

  const refresh = useCallback(async (): Promise<void> => {
    const requestedProject = projectId;
    if (!requestedProject) return;
    const existing = fullRefreshInFlight.current;
    if (existing?.projectId === requestedProject) return existing.promise;
    const promise = (async (): Promise<void> => {
      try {
        const [state, thread, modelList, runtime] = await Promise.all([
          request<PiResponse>(`/api/pi/state${qs(requestedProject)}`),
          request<PiResponse<{ messages?: unknown }>>(`/api/pi/thread${qs(requestedProject)}`),
          request<PiResponse<{ models?: unknown }>>(`/api/pi/models${qs(requestedProject)}`),
          request<PiStatus>('/api/pi/status'),
        ]);
        if (activeProject.current !== requestedProject) return;
        const stateData = (state.data || {}) as Record<string, unknown>;
        setSession(stateData);
        setMessages(normalizeMessages(thread.data?.messages));
        setModels(normalizeModels(modelList.data?.models));
        setBusy(Boolean(stateData.isStreaming));
        setStatus(runtime);
        setDisabled(false);
        setUnsupported(false);
        setError('');
      } catch (err) {
        if (activeProject.current !== requestedProject) return;
        if (isUnsupported(err)) {
          setUnsupported(true);
        } else if (err instanceof ApiError && err.status === 409) {
          setDisabled(true);
        } else {
          setError(err instanceof Error ? err.message : String(err));
        }
      } finally {
        if (activeProject.current === requestedProject) setLoading(false);
      }
    })();
    fullRefreshInFlight.current = { projectId: requestedProject, promise };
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
    try {
      const [state, thread] = await Promise.all([
        request<PiResponse>(`/api/pi/state${qs(requestedProject)}`),
        request<PiResponse<{ messages?: unknown }>>(`/api/pi/thread${qs(requestedProject)}`),
      ]);
      if (activeProject.current !== requestedProject) return;
      const stateData = (state.data || {}) as Record<string, unknown>;
      setSession(stateData);
      setMessages(normalizeMessages(thread.data?.messages));
      setBusy(Boolean(stateData.isStreaming));
      setDisabled(false);
      setUnsupported(false);
      setError('');
    } catch (err) {
      if (activeProject.current !== requestedProject) return;
      if (isUnsupported(err)) {
        setUnsupported(true);
      } else if (err instanceof ApiError && err.status === 409) {
        setDisabled(true);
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
    await simpleCommand('abort');
    setBusy(false);
  }, [simpleCommand]);

  const compact = useCallback(async () => {
    await simpleCommand('compact');
    await refresh();
  }, [simpleCommand, refresh]);

  const newSession = useCallback(async () => {
    await simpleCommand('new_session');
    setMessages([]);
    setDraft(emptyDraft());
    setUiRequests([]);
    await refresh();
  }, [simpleCommand, refresh]);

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
    loading, error, unsupported, disabled, messages, draft, busy, sending,
    session, models, uiRequests, status, sse,
    refresh, send, abort, compact, stopProcess, newSession, setModel, respond,
  };
}

