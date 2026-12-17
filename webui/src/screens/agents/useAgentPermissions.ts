/**
 * useAgentPermissions.ts — fetch `GET /api/permissions?agent_id=...` for one
 * agent's sidebar card.
 *
 * Deliberately independent from `useAgentChat`: a permission summary is
 * supporting context, so it loads in parallel with the thread and degrades
 * quietly (no toast, no spinner blocking the conversation).  The chat thread
 * and the live pending-approval count from the store keep working even when
 * this request fails.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { api } from '../../api/client';
import { normalizePermissions, type PermissionsView } from './permissions';

export interface AgentPermissionsState {
  permissions: PermissionsView | null;
  loading: boolean;
  error: string;
  reload: () => Promise<void>;
}

export function useAgentPermissions(agentId: string): AgentPermissionsState {
  const [permissions, setPermissions] = useState<PermissionsView | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const mountedRef = useRef(true);
  const requestRef = useRef(0);

  const load = useCallback(async (quiet = false): Promise<void> => {
    const request = requestRef.current + 1;
    requestRef.current = request;
    if (!quiet) setLoading(true);
    try {
      const data = await api.getPermissions({ agentId });
      if (!mountedRef.current || request !== requestRef.current) return;
      setPermissions(normalizePermissions(data));
      setError('');
    } catch (cause) {
      if (!mountedRef.current || request !== requestRef.current) return;
      // Never toast: the chat is the primary surface, permissions are extra.
      console.warn('[agents] could not load permission view', cause);
      setError(cause instanceof Error ? cause.message : String(cause));
    } finally {
      if (mountedRef.current && request === requestRef.current) setLoading(false);
    }
  }, [agentId]);

  useEffect(() => {
    mountedRef.current = true;
    requestRef.current += 1; // invalidate an in-flight request for the old id
    setPermissions(null);
    setError('');
    setLoading(true);
    void load();
    return () => {
      mountedRef.current = false;
      requestRef.current += 1;
    };
  }, [load]);

  const reload = useCallback(() => load(true), [load]);

  return { permissions, loading, error, reload };
}
