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
  const seen = useRef<Set<string>>(new Set());

  const refresh = useCallback(async (): Promise<void> => {
    if (!projectId) return;
    try {
      const [state, thread, modelList, runtime] = await Promise.all([
        request<PiResponse>(`/api/pi/state${qs(projectId)}`),
        request<PiResponse<{ messages?: unknown }>>(`/api/pi/thread${qs(projectId)}`),
        request<PiResponse<{ models?: unknown }>>(`/api/pi/models${qs(projectId)}`),
        request<PiStatus>('/api/pi/status'),
      ]);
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
      if (isUnsupported(err)) {
        setUnsupported(true);
      } else if (err instanceof ApiError && err.status === 409) {
        setDisabled(true);
      } else {
        setError(err instanceof Error ? err.message : String(err));
      }
    } finally {
      setLoading(false);
    }
  }, [projectId]);

  // Reset and load when the project changes.
  useEffect(() => {
    seen.current = new Set();
    setMessages([]);
    setDraft(emptyDraft());
    setSession({});
    setUiRequests([]);
    setError('');
    setDisabled(false);
    setUnsupported(false);
    setLoading(true);
    void refresh();
  }, [projectId, refresh]);

  // Fold live events.  `pi.settled` reconciles and closes the draft turn.
  useEffect(() => {
    if (!projectId) return;
    const fresh = events.filter((event) => (
      typeof event.type === 'string'
      && event.type.startsWith('pi.')
      && String(event.data?.project_id || '') === projectId
      && !seen.current.has(event.id)
    ));
    if (!fresh.length) return;
    for (const event of fresh) seen.current.add(event.id);
    if (seen.current.size > 5000) seen.current = new Set();

    setDraft((prev) => fresh.reduce((acc, event) => foldEvent(acc, event), prev));

    const incoming = fresh
      .map((event) => uiRequestOf(event))
      .filter((item): item is PiUiRequest => item !== null);
    if (incoming.length) {
      setUiRequests((prev) => {
        const ids = new Set(incoming.map((item) => item.requestId));
        return [...prev.filter((item) => !ids.has(item.requestId)), ...incoming];
      });
    }

    if (fresh.some((event) => event.type === 'pi.run.start')) setBusy(true);
    if (fresh.some((event) => event.type === 'pi.settled')) {
      setBusy(false);
      setDraft(emptyDraft());
      void refresh();
    }
  }, [events, projectId, refresh]);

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

