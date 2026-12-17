/**
 * Event ordering and refresh coalescing for the pi screen.
 *
 * These helpers deliberately have no React dependency so the failure modes
 * that wedged the tab can be reproduced with `node --test`.
 */

/**
 * @typedef {{id?: string, type?: string, seq?: number, data?: Record<string, unknown>}} PiEvent
 * @typedef {{seq: number, unsequenced: Set<string>}} PiEventCursor
 */

/** @returns {PiEventCursor} */
export function createPiEventCursor() {
  return { seq: 0, unsequenced: new Set() };
}

/**
 * Consume each event at most once.
 *
 * The previous implementation emptied its whole seen-id Set at 5000 entries.
 * The store still held the latest 300 events, so the next effect pass replayed
 * those events (including settled markers) into the draft.  A monotonic cursor
 * makes an eviction impossible: old store entries stay below the cursor.
 *
 * @param {PiEvent[]} events
 * @param {string} projectId
 * @param {PiEventCursor} cursor
 * @returns {PiEvent[]}
 */
export function consumePiEvents(events, projectId, cursor) {
  const threshold = Number(cursor.seq) || 0;
  /** @type {PiEvent[]} */
  const fresh = [];
  let maxSeq = threshold;
  for (const event of events || []) {
    if (!event || typeof event.type !== 'string' || !event.type.startsWith('pi.')) continue;
    if (String(event.data?.project_id || '') !== projectId) continue;
    const seq = Number(event.seq) || 0;
    if (seq > 0) {
      if (seq <= threshold) continue;
      fresh.push(event);
      if (seq > maxSeq) maxSeq = seq;
      continue;
    }
    const id = String(event.id || '');
    if (id && cursor.unsequenced.has(id)) continue;
    if (id) cursor.unsequenced.add(id);
    fresh.push(event);
  }
  cursor.seq = maxSeq;
  return fresh;
}

/**
 * Advance the cursor past every event already in the store.
 *
 * `newSession` calls this after the server accepted `new_session`: events from
 * the previous session must not fold into the fresh thread, while events that
 * arrive afterwards (and carry higher sequence numbers) still flow normally.
 * Returning nothing makes the intent explicit: the drained batch is discarded,
 * not replayed.
 *
 * @param {PiEvent[]} events
 * @param {string} projectId
 * @param {PiEventCursor} cursor
 * @returns {void}
 */
export function drainPiEvents(events, projectId, cursor) {
  consumePiEvents(events, projectId, cursor);
}

/**
 * Coalesce a burst of settle notifications into one single-flight refresh.
 *
 * A settled event is a reconciliation signal, not a reason to issue four HTTP
 * requests.  At most one run is queued and at most one run is in flight.
 *
 * @param {() => Promise<unknown>} run
 * @param {{delay?: number, setTimer?: typeof setTimeout, clearTimer?: typeof clearTimeout}} [options]
 */
export function createCoalescedRefresh(run, options = {}) {
  const delay = Math.max(0, Number(options.delay ?? 150));
  const setTimer = options.setTimer || setTimeout;
  const clearTimer = options.clearTimer || clearTimeout;
  /** @type {ReturnType<typeof setTimeout> | null} */
  let timer = null;
  /** @type {Promise<unknown> | null} */
  let inFlight = null;

  async function execute() {
    if (timer !== null) {
      clearTimer(timer);
      timer = null;
    }
    if (inFlight) return inFlight;
    const current = Promise.resolve().then(run);
    inFlight = current;
    try {
      return await current;
    } finally {
      if (inFlight === current) inFlight = null;
    }
  }

  return {
    schedule() {
      if (timer !== null) return;
      timer = setTimer(() => {
        timer = null;
        void execute().catch(() => undefined);
      }, delay);
    },
    refreshNow() {
      return execute();
    },
    cancel() {
      if (timer !== null) {
        clearTimer(timer);
        timer = null;
      }
    },
  };
}
