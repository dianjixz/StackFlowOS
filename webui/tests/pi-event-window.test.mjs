import assert from 'node:assert/strict';
import test from 'node:test';

import {
  consumePiEvents,
  createCoalescedRefresh,
  createPiEventCursor,
  drainPiEvents,
} from '../src/screens/pi/eventWindow.mjs';

function event(seq, type = 'pi.delta', projectId = 'p-1') {
  return {
    id: `ev-${seq}`,
    seq,
    type,
    data: { project_id: projectId, text: String(seq) },
  };
}

test('event cursor never replays the stored tail after thousands of events', () => {
  const cursor = createPiEventCursor();
  /** @type {ReturnType<typeof event>[]} */
  let store = [];
  for (let seq = 1; seq <= 6000; seq += 1) {
    const next = event(seq);
    store = [...store, next].slice(-300);
    assert.equal(consumePiEvents(store, 'p-1', cursor).length, 1);
  }
  assert.equal(cursor.seq, 6000);
  assert.equal(consumePiEvents(store, 'p-1', cursor).length, 0);

  // The old implementation reset the Set and replayed the complete store tail.
  const oldSeen = new Set(store.map((row) => row.id));
  oldSeen.clear();
  const oldReplay = store.filter((row) => !oldSeen.has(row.id));
  assert.equal(oldReplay.length, 300);
});

test('settled reconciliation is debounced and single-flight', async () => {
  let calls = 0;
  let release;
  const gate = new Promise((resolve) => { release = resolve; });
  const refresh = createCoalescedRefresh(async () => {
    calls += 1;
    await gate;
  }, { delay: 5 });

  for (let index = 0; index < 50; index += 1) refresh.schedule();
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(calls, 1);

  for (let index = 0; index < 50; index += 1) refresh.schedule();
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(calls, 1, 'a queued burst shares the in-flight refresh');

  release();
  await new Promise((resolve) => setTimeout(resolve, 20));
  refresh.schedule();
  await new Promise((resolve) => setTimeout(resolve, 20));
  assert.equal(calls, 2);
  refresh.cancel();
});

test('project filtering happens before the cursor advances', () => {
  const cursor = createPiEventCursor();
  const store = [
    event(10, 'pi.delta', 'p-1'),
    event(20, 'pi.delta', 'p-2'),
  ];
  assert.deepEqual(
    consumePiEvents(store, 'p-1', cursor).map((row) => row.seq),
    [10],
  );
  assert.equal(cursor.seq, 10);
  assert.deepEqual(
    consumePiEvents(store, 'p-2', createPiEventCursor()).map((row) => row.seq),
    [20],
  );
});

test('draining events fences off the old turn before a new session', () => {
  const cursor = createPiEventCursor();
  const oldTurn = [event(1, 'pi.delta'), event(2, 'pi.settled')];

  // Before `new_session` is accepted the old turn has already hit the store.
  drainPiEvents(oldTurn, 'p-1', cursor);
  assert.equal(cursor.seq, 2);

  // A later effect pass sees the same tail: nothing from the old turn replays.
  assert.deepEqual(consumePiEvents(oldTurn, 'p-1', cursor), []);

  // Events from the fresh session (higher sequence) still arrive normally.
  const fresh = consumePiEvents([...oldTurn, event(3, 'pi.delta')], 'p-1', cursor);
  assert.deepEqual(fresh.map((row) => row.seq), [3]);
});
