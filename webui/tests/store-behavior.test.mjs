/**
 * Behaviour tests for the console store (SSE reducer + chat/history helpers).
 *
 * The rest of the frontend suite is largely textual; these tests actually
 * execute `src/state/store.ts` (bundled with the installed esbuild) against a
 * fake `fetch`, `EventSource` and timer window, covering the races that the
 * operator hit in production:
 *
 *   * the SSE replay backlog must not leak a background topic before the
 *     `/api/state` snapshot lands, and boot must wait for the snapshot;
 *   * `chat.threads` / snapshot switches must drop pending deltas and stream;
 *   * `GET /api/chat?limit=200` history must merge without losing SSE arrivals
 *     and must ignore responses for a topic that is no longer active;
 *   * `approval.timeout` must record the timeout and raise an error toast.
 */

import assert from 'node:assert/strict';
import { after, afterEach, before, test } from 'node:test';
import { mkdtemp, readdir, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as esbuild from 'esbuild';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const WEBUI_ROOT = path.resolve(HERE, '..');
const BUNDLE_PATH = path.join(await mkdtemp(path.join(tmpdir(), 'sfo-store-behavior-')), 'store.mjs');

/** Vite's `import.meta.glob` is not available in plain Node: expand it. */
function i18nGlobPlugin() {
  return {
    name: 'expand-i18n-glob',
    setup(build) {
      build.onLoad({ filter: /i18n[\\/]index\.ts$/ }, async (args) => {
        const source = await readFile(args.path, 'utf8');
        const keysDir = path.join(path.dirname(args.path), 'keys');
        const files = (await readdir(keysDir)).filter((name) => name.endsWith('.ts')).sort();
        const imports = files
          .map((name, index) => `import * as __keys_${index} from './keys/${name}';`)
          .join('\n');
        const entries = files
          .map((name, index) => `${JSON.stringify(`./keys/${name}`)}: __keys_${index}`)
          .join(', ');
        const patched = source.replace(
          /const modules = import\.meta\.glob<DictModule>\([^;]*\);/,
          `const modules: Record<string, DictModule> = { ${entries} };`,
        );
        if (patched === source) {
          throw new Error('i18n/index.ts no longer uses the expected import.meta.glob shape');
        }
        return {
          contents: `${imports}\n${patched}`,
          loader: 'ts',
          resolveDir: path.dirname(args.path),
        };
      });
    },
  };
}

/** The store only needs the toast bridge; Astryx's React host is irrelevant here. */
function toastHostStubPlugin() {
  return {
    name: 'stub-astryx-toast-host',
    setup(build) {
      build.onResolve({ filter: /^@astryxdesign\/core\/Toast$/ }, () => ({
        path: 'astryx-toast-stub',
        namespace: 'stub',
      }));
      build.onLoad({ filter: /.*/, namespace: 'stub' }, () => ({
        contents: 'export function useToast() { return function showToast() {}; }',
        loader: 'js',
      }));
    },
  };
}

before(async () => {
  await esbuild.build({
    stdin: {
      contents: [
        "export * from './src/state/store.ts';",
        "export { isPatrolHeartbeat, matchesPatrolVisibility, toEventRow } from './src/screens/events/model.ts';",
        "export { bindToast } from './src/ui/toast.ts';",
      ].join('\n'),
      resolveDir: WEBUI_ROOT,
      sourcefile: 'store-behavior-entry.ts',
      loader: 'ts',
    },
    bundle: true,
    format: 'esm',
    platform: 'node',
    target: 'node22',
    outfile: BUNDLE_PATH,
    logLevel: 'silent',
    plugins: [i18nGlobPlugin(), toastHostStubPlugin()],
  });
});

after(async () => {
  await rm(path.dirname(BUNDLE_PATH), { recursive: true, force: true });
});

let moduleCounter = 0;
/** Import a fresh copy of the bundle so each test gets pristine module state. */
async function freshStore() {
  moduleCounter += 1;
  return import(`${pathToFileURL(BUNDLE_PATH).href}?case=${moduleCounter}`);
}

const ORIGINALS = {
  window: globalThis.window,
  fetch: globalThis.fetch,
  EventSource: globalThis.EventSource,
};

function restoreGlobals() {
  if (ORIGINALS.window === undefined) delete globalThis.window;
  else globalThis.window = ORIGINALS.window;
  if (ORIGINALS.fetch === undefined) delete globalThis.fetch;
  else globalThis.fetch = ORIGINALS.fetch;
  if (ORIGINALS.EventSource === undefined) delete globalThis.EventSource;
  else globalThis.EventSource = ORIGINALS.EventSource;
}

afterEach(() => restoreGlobals());

/**
 * Fake browser window: `window.setTimeout` is captured instead of scheduled
 * so the 70ms delta coalescer and the debounced refresh can be driven exactly.
 */
function fakeWindow() {
  let nextId = 1;
  const timers = new Map();
  const storage = new Map();
  const window = {
    localStorage: {
      getItem(key) {
        return storage.has(key) ? storage.get(key) : null;
      },
      setItem(key, value) {
        storage.set(key, String(value));
      },
    },
    setTimeout(fn, ms = 0) {
      const id = nextId;
      nextId += 1;
      timers.set(id, { fn, ms });
      return id;
    },
    clearTimeout(id) {
      timers.delete(id);
    },
  };
  return {
    window,
    timers,
    timersWithDelay: (ms) => [...timers.values()].filter((timer) => timer.ms === ms).length,
    runTimers(ms) {
      for (const [id, timer] of [...timers]) {
        if (ms !== undefined && timer.ms !== ms) continue;
        timers.delete(id);
        timer.fn();
      }
    },
  };
}

function envelope(data) {
  return {
    status: 200,
    ok: true,
    json: async () => ({ ok: true, data }),
  };
}

function snapshot(overrides = {}) {
  return {
    sys: { last_seq: 0, transport: 'inproc' },
    units: [],
    projects: [],
    agents: [],
    leases: [],
    approvals: [],
    rules: [],
    events: [],
    config: {},
    stats: {},
    context: null,
    chat: [],
    chat_threads: [],
    chat_active_thread_id: null,
    ...overrides,
  };
}

function chatMessage(id, role, text, ts, extra = {}) {
  return { id, role, text, ts, ...extra };
}

function thread(id, active = false, extra = {}) {
  return {
    id,
    title: id,
    created_at: 1,
    updated_at: 1,
    archived: false,
    message_count: 0,
    busy: false,
    active,
    ...extra,
  };
}

function installFetch(handler) {
  const calls = [];
  const fn = async (url, init) => {
    calls.push({ url, init });
    if (typeof handler === 'function') return handler(url, init);
    return envelope(snapshot());
  };
  fn.calls = calls;
  globalThis.fetch = fn;
  return fn;
}

function installEventSource() {
  const instances = [];
  class FakeEventSource {
    constructor(url) {
      this.url = url;
      this.listeners = new Map();
      this.closed = false;
      instances.push(this);
    }

    addEventListener(type, handler) {
      const list = this.listeners.get(type) || [];
      list.push(handler);
      this.listeners.set(type, list);
    }

    close() {
      this.closed = true;
    }

    emit(type, event = {}) {
      for (const handler of this.listeners.get(type) || []) handler(event);
    }
  }
  globalThis.EventSource = FakeEventSource;
  return instances;
}

/** A snapshot with one active main topic and a background topic. */
function mainSnapshot(overrides = {}) {
  return snapshot({
    sys: { last_seq: 0, transport: 'inproc' },
    chat_threads: [thread('t-main', true), thread('t-bg')],
    chat_active_thread_id: 't-main',
    chat: [
      chatMessage('m-old', 'user', 'hello', 100),
      chatMessage('m-reply', 'assistant', 'hi', 200),
    ],
    ...overrides,
  });
}

test('bootStore waits for /api/state before opening SSE from the snapshot cursor', async () => {
  const win = fakeWindow();
  globalThis.window = win.window;
  const sseInstances = installEventSource();

  let releaseSnapshot;
  const gate = new Promise((resolve) => { releaseSnapshot = resolve; });
  const fetchCalls = [];
  globalThis.fetch = async (url) => {
    fetchCalls.push(url);
    await gate;
    return envelope(mainSnapshot({
      sys: { last_seq: 42, transport: 'inproc' },
      events: [{ seq: 42, id: 'ev-42', type: 'sys.ready', ts: 1000, data: {} }],
    }));
  };

  const store = await freshStore();
  const booting = store.bootStore();
  await Promise.resolve();

  assert.deepEqual(fetchCalls, ['/api/state'], 'boot must fetch the snapshot first');
  assert.equal(sseInstances.length, 0, 'SSE must not open before the snapshot lands');
  assert.equal(store.getState().loaded, false);

  releaseSnapshot();
  const snapshotData = await booting;
  assert.equal(snapshotData.sys.last_seq, 42);

  assert.equal(sseInstances.length, 1, 'SSE opens once after the snapshot');
  assert.equal(sseInstances[0].url, '/api/events/stream?since=42', 'SSE starts at the snapshot cursor');
  assert.equal(store.getState().loaded, true);
  assert.deepEqual(store.getState().chat.map((item) => item.id), ['m-old', 'm-reply']);
  assert.equal(store.getState().chatActiveThreadId, 't-main');
  assert.equal(store.getState().sse, 'connecting');
});

test('pre-snapshot chat backlog never leaks into the visible transcript', async () => {
  const win = fakeWindow();
  globalThis.window = win.window;
  installFetch();
  installEventSource();
  const store = await freshStore();

  // A replay window from the previous stream: background topic deltas, typing,
  // steps and messages, plus a topic switch event, all before the snapshot.
  store.applyEvent({
    seq: 1,
    id: 'ev-1',
    type: 'chat.threads',
    ts: 10,
    data: { threads: [thread('t-bg', true)], active_thread_id: 't-bg' },
  });
  store.applyEvent({
    seq: 2,
    id: 'ev-2',
    type: 'chat.delta',
    ts: 11,
    data: { thread_id: 't-bg', delta: 'BACKGROUND', message_id: 'reply-bg', role: 'assistant' },
  });
  store.applyEvent({
    seq: 3,
    id: 'ev-3',
    type: 'chat.typing',
    ts: 12,
    data: { thread_id: 't-bg', typing: true },
  });
  store.applyEvent({
    seq: 4,
    id: 'ev-4',
    type: 'chat.step',
    ts: 13,
    data: { thread_id: 't-bg', tool: 'fs.read', ok: true, summary: 'bg step' },
  });
  store.applyEvent({
    seq: 5,
    id: 'ev-5',
    type: 'chat.message',
    ts: 14,
    data: chatMessage('bg-msg', 'assistant', 'background reply', 14, { thread_id: 't-bg' }),
  });
  store.applyEvent({
    seq: 6,
    id: 'ev-6',
    type: 'chat.delta',
    ts: 15,
    // Legacy event without a topic id: still must not seed a pre-snapshot stream.
    data: { delta: 'LEGACY', message_id: 'legacy-reply', role: 'assistant' },
  });

  let state = store.getState();
  assert.equal(state.loaded, false);
  assert.deepEqual(state.chat, [], 'no chat message may be visible before the snapshot');
  assert.equal(state.chatActiveThreadId, null);
  assert.equal(state.stream.active, false);
  assert.equal(state.stream.text, '');
  assert.equal(state.typing, false);
  assert.deepEqual(state.chatSteps, []);
  assert.equal(win.timersWithDelay(70), 0, 'no delta flush was scheduled');

  // The first snapshot replaces chat state and clears any leftover stream.
  store.applySnapshot(mainSnapshot({ sys: { last_seq: 20, transport: 'inproc' } }));
  state = store.getState();
  assert.equal(state.loaded, true);
  assert.equal(state.chatActiveThreadId, 't-main');
  assert.deepEqual(state.chat.map((item) => item.id), ['m-old', 'm-reply']);
  assert.equal(state.stream.active, false);
  assert.equal(state.stream.text, '');
  assert.equal(state.typing, false);
  assert.deepEqual(state.chatSteps, []);
  assert.equal(win.timersWithDelay(70), 0);
});

test('bootStore still opens SSE as a fallback when the snapshot fails', async () => {
  const win = fakeWindow();
  globalThis.window = win.window;
  const sseInstances = installEventSource();
  globalThis.fetch = async () => {
    throw new Error('backend down');
  };

  const store = await freshStore();
  const result = await store.bootStore();

  assert.equal(result, null);
  assert.equal(store.getState().loaded, false);
  assert.equal(store.getState().error?.code, 'NETWORK');
  assert.equal(sseInstances.length, 1, 'fallback SSE still opens so the console is not dead');
  assert.equal(sseInstances[0].url, '/api/events/stream?since=0');

  // A chat backlog delivered on the fallback stream must stay invisible until
  // the retry snapshot lands, then the snapshot replaces it cleanly.
  sseInstances[0].emit('message', {
    data: JSON.stringify({
      seq: 11,
      id: 'ev-11',
      type: 'chat.delta',
      ts: 50,
      data: { thread_id: 't-bg', delta: 'LATE', message_id: 'reply-late', role: 'assistant' },
    }),
  });
  assert.equal(store.getState().stream.active, false);
  assert.equal(store.getState().stream.text, '');

  store.applySnapshot(mainSnapshot({
    sys: { last_seq: 12, transport: 'inproc' },
  }));
  assert.equal(store.getState().loaded, true);
  assert.deepEqual(store.getState().chat.map((item) => item.id), ['m-old', 'm-reply']);
  assert.equal(store.getState().stream.active, false);
});

test('forActive ignores thread-scoped events until that topic is active', async () => {
  const win = fakeWindow();
  globalThis.window = win.window;
  installFetch();
  installEventSource();
  const store = await freshStore();

  // Loaded, but no active topic yet (e.g. a snapshot without a topic id).
  store.applySnapshot(snapshot({
    chat_threads: [thread('t-bg')],
    chat_active_thread_id: null,
    chat: [],
  }));
  assert.equal(store.getState().chatActiveThreadId, null);

  store.applyEvent({
    seq: 1,
    id: 'ev-1',
    type: 'chat.delta',
    ts: 100,
    data: { thread_id: 't-bg', delta: 'BACKGROUND', message_id: 'r-bg', role: 'assistant' },
  });
  store.applyEvent({
    seq: 2,
    id: 'ev-2',
    type: 'chat.typing',
    ts: 101,
    data: { thread_id: 't-bg', typing: true },
  });
  store.applyEvent({
    seq: 3,
    id: 'ev-3',
    type: 'chat.step',
    ts: 102,
    data: { thread_id: 't-bg', tool: 'fs.read', ok: true, summary: 'bg' },
  });
  store.applyEvent({
    seq: 4,
    id: 'ev-4',
    type: 'chat.message',
    ts: 103,
    data: chatMessage('bg-msg', 'assistant', 'bg', 103, { thread_id: 't-bg' }),
  });

  let state = store.getState();
  assert.equal(state.lastSeq, 4, 'background events still advance the cursor');
  assert.equal(state.stream.active, false);
  assert.equal(state.stream.text, '');
  assert.equal(state.typing, false);
  assert.deepEqual(state.chatSteps, []);
  assert.deepEqual(state.chat, []);
  assert.equal(win.timersWithDelay(70), 0);

  // Activating t-bg via chat.threads (null -> id) makes its events visible.
  store.applyEvent({
    seq: 5,
    id: 'ev-5',
    type: 'chat.threads',
    ts: 104,
    data: { threads: [thread('t-bg', true)], active_thread_id: 't-bg' },
  });
  assert.equal(store.getState().chatActiveThreadId, 't-bg');

  store.applyEvent({
    seq: 6,
    id: 'ev-6',
    type: 'chat.delta',
    ts: 105,
    data: { thread_id: 't-bg', delta: 'HELLO', message_id: 'r-bg', role: 'assistant' },
  });
  win.runTimers(70);
  state = store.getState();
  assert.equal(state.stream.active, true);
  assert.equal(state.stream.text, 'HELLO');

  store.applyEvent({
    seq: 7,
    id: 'ev-7',
    type: 'chat.typing',
    ts: 106,
    data: { thread_id: 't-bg', typing: true },
  });
  store.applyEvent({
    seq: 8,
    id: 'ev-8',
    type: 'chat.message',
    ts: 107,
    data: chatMessage('m-bg-reply', 'assistant', 'done', 107, { thread_id: 't-bg' }),
  });
  state = store.getState();
  assert.deepEqual(state.chat.map((item) => item.id), ['m-bg-reply']);
  assert.equal(state.stream.active, false, 'assistant message resets the stream');
});

test('chat.threads switch discards pending deltas and clears the stream', async () => {
  const win = fakeWindow();
  globalThis.window = win.window;
  const fetchMock = installFetch(() => envelope(mainSnapshot({
    chat_threads: [thread('t-a'), thread('t-b', true)],
    chat_active_thread_id: 't-b',
    chat: [chatMessage('m-b', 'user', 'topic b', 500)],
  })));
  installEventSource();
  const store = await freshStore();
  store.applySnapshot(snapshot({
    chat_threads: [thread('t-a', true), thread('t-b')],
    chat_active_thread_id: 't-a',
    chat: [chatMessage('m-a', 'user', 'topic a', 100)],
  }));

  // Build a live stream, then queue a second delta that has not flushed yet.
  store.applyEvent({
    seq: 1,
    id: 'ev-1',
    type: 'chat.delta',
    ts: 10,
    data: { thread_id: 't-a', delta: 'partial', message_id: 'r-a', role: 'assistant' },
  });
  win.runTimers(70);
  assert.equal(store.getState().stream.active, true);
  assert.equal(store.getState().stream.text, 'partial');

  store.applyEvent({
    seq: 2,
    id: 'ev-2',
    type: 'chat.delta',
    ts: 11,
    data: { thread_id: 't-a', delta: ' LEAK', message_id: 'r-a', role: 'assistant' },
  });
  assert.equal(win.timersWithDelay(70), 1, 'second delta is waiting for the 70ms flush');

  store.applyEvent({
    seq: 3,
    id: 'ev-3',
    type: 'chat.threads',
    ts: 12,
    data: {
      threads: [thread('t-a'), thread('t-b', true)],
      active_thread_id: 't-b',
    },
  });

  let state = store.getState();
  assert.equal(state.chatActiveThreadId, 't-b');
  assert.deepEqual(state.chat, [], 'old transcript is dropped on a switch');
  assert.equal(state.stream.active, false);
  assert.equal(state.stream.text, '');
  assert.equal(state.typing, false);
  assert.deepEqual(state.chatSteps, []);
  assert.equal(win.timersWithDelay(70), 0, 'pending delta timer is discarded on a switch');

  // Even when the scheduled snapshot refresh resolves, the old delta cannot leak.
  win.runTimers(0);
  assert.equal(fetchMock.calls.length, 1, 'switch triggers one snapshot refresh');
  await new Promise((resolve) => setTimeout(resolve, 0));
  await new Promise((resolve) => setTimeout(resolve, 0));
  state = store.getState();
  assert.equal(state.stream.active, false);
  assert.equal(state.stream.text, '');
  assert.deepEqual(state.chat.map((item) => item.id), ['m-b']);
});

test('chat.threads null -> id switch and snapshot switch both clear a pending stream', async () => {
  const win = fakeWindow();
  globalThis.window = win.window;
  installFetch(() => envelope(snapshot()));
  installEventSource();
  const store = await freshStore();

  // Loaded with no active topic, then a legacy threadless delta starts a stream.
  store.applySnapshot(snapshot({ chat_threads: [thread('t-a')], chat_active_thread_id: null }));
  store.applyEvent({
    seq: 1,
    id: 'ev-1',
    type: 'chat.delta',
    ts: 10,
    data: { delta: 'pre-topic', message_id: 'r-pre', role: 'assistant' },
  });
  win.runTimers(70);
  assert.equal(store.getState().stream.active, true);
  store.applyEvent({
    seq: 2,
    id: 'ev-2',
    type: 'chat.delta',
    ts: 11,
    data: { delta: ' pending', message_id: 'r-pre', role: 'assistant' },
  });
  assert.equal(win.timersWithDelay(70), 1);

  // null -> id counts as a switch.
  store.applyEvent({
    seq: 3,
    id: 'ev-3',
    type: 'chat.threads',
    ts: 12,
    data: { threads: [thread('t-a', true)], active_thread_id: 't-a' },
  });
  let state = store.getState();
  assert.equal(state.chatActiveThreadId, 't-a');
  assert.equal(state.stream.active, false);
  assert.equal(state.stream.text, '');
  assert.deepEqual(state.chat, []);
  assert.equal(win.timersWithDelay(70), 0);

  // A snapshot that switches topics also replaces the transcript and stream.
  store.applyEvent({
    seq: 4,
    id: 'ev-4',
    type: 'chat.delta',
    ts: 13,
    data: { thread_id: 't-a', delta: 'in-flight', message_id: 'r-a', role: 'assistant' },
  });
  win.runTimers(70);
  assert.equal(store.getState().stream.active, true);
  store.applySnapshot(snapshot({
    chat_threads: [thread('t-a'), thread('t-b', true)],
    chat_active_thread_id: 't-b',
    chat: [chatMessage('m-b', 'user', 'topic b', 500)],
  }));
  state = store.getState();
  assert.equal(state.chatActiveThreadId, 't-b');
  assert.deepEqual(state.chat.map((item) => item.id), ['m-b']);
  assert.equal(state.stream.active, false);
  assert.equal(state.stream.text, '');
});

test('applyChatHistory merges 200 messages, keeps SSE arrivals and rejects stale topics', async () => {
  const win = fakeWindow();
  globalThis.window = win.window;
  installFetch();
  installEventSource();
  const store = await freshStore();

  const recent = Array.from({ length: 80 }, (_, index) => {
    const seq = index + 121;
    return chatMessage(`m-${seq}`, index % 2 ? 'assistant' : 'user', `msg ${seq}`, seq * 10);
  });
  store.applySnapshot(snapshot({
    sys: { last_seq: 1000, transport: 'inproc' },
    chat_threads: [thread('t-main', true), thread('t-old')],
    chat_active_thread_id: 't-main',
    chat: recent,
  }));

  // An SSE message arrives while the 200-message history request is in flight.
  store.applyEvent({
    seq: 1001,
    id: 'ev-new',
    type: 'chat.message',
    ts: 3000,
    data: chatMessage('m-new', 'assistant', 'fresh over SSE', 3000, { thread_id: 't-main' }),
  });
  assert.equal(store.getState().chat.length, 81);

  // The backend returns the full 200-message history for the active topic.
  const fullHistory = Array.from({ length: 200 }, (_, index) => {
    const seq = index + 1;
    return chatMessage(`m-${seq}`, seq % 2 ? 'user' : 'assistant', `msg ${seq}`, seq * 10);
  });
  const merged = store.applyChatHistory({
    messages: fullHistory,
    busy: true,
    thread_id: 't-main',
  }, 't-main');

  assert.equal(merged.accepted, true);
  assert.equal(merged.busy, true, 'server busy is returned so a reload mid-turn shows Stop');
  const chat = store.getState().chat;
  assert.equal(chat.length, 201, '200 history rows plus the SSE arrival, no duplicates');
  assert.equal(new Set(chat.map((item) => item.id)).size, 201);
  assert.ok(chat.some((item) => item.id === 'm-1'), 'oldest history row is retained');
  assert.ok(chat.some((item) => item.id === 'm-200'), 'newest history row is retained');
  assert.ok(chat.some((item) => item.id === 'm-new'), 'SSE arrival survived the merge');
  assert.equal(chat[chat.length - 1].id, 'm-new');
  for (let index = 1; index < chat.length; index += 1) {
    assert.ok((chat[index].ts || 0) >= (chat[index - 1].ts || 0), 'merged transcript stays sorted');
  }

  // A late response for the previous topic must not overwrite the active one.
  const stale = store.applyChatHistory({
    messages: [chatMessage('old-topic', 'user', 'stale', 5)],
    busy: false,
    thread_id: 't-old',
  }, 't-old');
  assert.equal(stale.accepted, false);
  assert.equal(store.getState().chat.length, 201);
  assert.ok(!store.getState().chat.some((item) => item.id === 'old-topic'));

  // A response whose own thread_id disagrees with the request is also rejected.
  const mismatched = store.applyChatHistory({
    messages: [chatMessage('wrong-thread', 'user', 'wrong', 6)],
    busy: false,
    thread_id: 't-old',
  }, 't-main');
  assert.equal(mismatched.accepted, false);
  assert.ok(!store.getState().chat.some((item) => item.id === 'wrong-thread'));

  // Switching topics drops the old transcript; the new topic's history merges.
  store.applyEvent({
    seq: 1002,
    id: 'ev-switch',
    type: 'chat.threads',
    ts: 3100,
    data: { threads: [thread('t-main'), thread('t-old', true)], active_thread_id: 't-old' },
  });
  assert.deepEqual(store.getState().chat, []);
  const staleAfterSwitch = store.applyChatHistory({
    messages: [chatMessage('m-2', 'user', 'topic main', 20)],
    busy: false,
    thread_id: 't-main',
  }, 't-main');
  assert.equal(staleAfterSwitch.accepted, false, 'requested topic is no longer active');

  const switched = store.applyChatHistory({
    messages: [chatMessage('old-1', 'user', 'topic old', 10), chatMessage('old-2', 'assistant', 'ok', 20)],
    busy: false,
    thread_id: 't-old',
  }, 't-old');
  assert.equal(switched.accepted, true);
  assert.equal(switched.busy, false);
  assert.deepEqual(store.getState().chat.map((item) => item.id), ['old-1', 'old-2']);
});

test('approval.timeout records recent timeouts, merges API rows and raises an error toast', async () => {
  const win = fakeWindow();
  globalThis.window = win.window;
  installFetch();
  installEventSource();
  const store = await freshStore();

  const toasts = [];
  store.bindToast((options) => toasts.push(options));
  store.applySnapshot(mainSnapshot({ sys: { last_seq: 5, transport: 'inproc' } }));

  const firstExpired = 1_700_000_000_000;
  store.applyEvent({
    seq: 10,
    id: 'ev-timeout-1',
    type: 'approval.timeout',
    ts: firstExpired,
    data: {
      request_id: 'req-1',
      status: 'expired',
      principal: 'agent-coder-1',
      capability: 'shell.exec',
      risk: 'high',
      project_id: 'p-1',
      escalation: { request_id: 'req-1', expired_at: firstExpired, source: 'sweep' },
    },
  });

  let state = store.getState();
  assert.equal(state.approvalTimeouts.length, 1);
  assert.deepEqual(
    {
      request_id: state.approvalTimeouts[0].request_id,
      principal: state.approvalTimeouts[0].principal,
      capability: state.approvalTimeouts[0].capability,
      risk: state.approvalTimeouts[0].risk,
      project_id: state.approvalTimeouts[0].project_id,
      expired_at: state.approvalTimeouts[0].expired_at,
      source: state.approvalTimeouts[0].source,
    },
    {
      request_id: 'req-1',
      principal: 'agent-coder-1',
      capability: 'shell.exec',
      risk: 'high',
      project_id: 'p-1',
      expired_at: firstExpired,
      source: 'sweep',
    },
  );
  assert.ok(state.events.some((event) => event.type === 'approval.timeout'));

  assert.equal(toasts.length, 1, 'a timeout raises one visible toast');
  assert.equal(toasts[0].type, 'error', 'toast uses the error/alert style');
  assert.match(toasts[0].body, /agent-coder-1/, 'toast names the principal');
  assert.match(toasts[0].body, /shell\.exec/, 'toast names the capability');
  assert.ok(toasts[0].autoHideDuration >= 6000, 'timeout toast stays long enough to notice');

  // A replay of the same request (new seq, same request_id) updates without
  // duplicating the row or firing a second toast.
  store.applyEvent({
    seq: 11,
    id: 'ev-timeout-1b',
    type: 'approval.timeout',
    ts: firstExpired + 10,
    data: {
      request_id: 'req-1',
      principal: 'agent-coder-1',
      capability: 'shell.exec',
      risk: 'high',
      project_id: 'p-1',
      escalation: { expired_at: firstExpired, source: 'poll' },
    },
  });
  assert.equal(store.getState().approvalTimeouts.length, 1);
  assert.equal(toasts.length, 1);

  // A second timeout arrives over SSE, newest first.
  const secondExpired = firstExpired + 60_000;
  store.applyEvent({
    seq: 12,
    id: 'ev-timeout-2',
    type: 'approval.timeout',
    ts: secondExpired,
    data: {
      request_id: 'req-2',
      status: 'expired',
      principal: 'agent-writer-2',
      capability: 'fs.write',
      risk: 'medium',
      project_id: 'p-2',
      escalation: { request_id: 'req-2', expired_at: secondExpired, source: 'decide' },
    },
  });
  state = store.getState();
  assert.deepEqual(state.approvalTimeouts.map((item) => item.request_id), ['req-2', 'req-1']);
  assert.equal(toasts.length, 2);

  // `GET /api/approvals` returns `timeouts`; merge them without duplicates.
  store.applyApprovalTimeouts([
    {
      request_id: 'req-2',
      principal: 'agent-writer-2',
      capability: 'fs.write',
      risk: 'medium',
      project_id: 'p-2',
      expired_at: secondExpired,
      source: 'decide',
    },
    {
      request_id: 'req-3',
      principal: 'agent-coder-7',
      capability: 'net.fetch',
      risk: 'high',
      project_id: 'p-3',
      expired_at: firstExpired - 1000,
      source: 'poll',
    },
  ]);
  state = store.getState();
  assert.deepEqual(
    state.approvalTimeouts.map((item) => item.request_id),
    ['req-2', 'req-1', 'req-3'],
    'API rows merge by request id and stay newest first',
  );
  assert.equal(state.approvalTimeouts[2].source, 'poll');

  // Closing the banner drops rows; new SSE timeouts can still raise it again.
  store.dismissApprovalTimeouts(['req-3']);
  assert.deepEqual(store.getState().approvalTimeouts.map((item) => item.request_id), ['req-2', 'req-1']);
  store.applyApprovalTimeouts([
    {
      request_id: 'req-3',
      principal: 'agent-coder-7',
      capability: 'net.fetch',
      risk: 'high',
      expired_at: firstExpired - 1000,
      source: 'poll',
    },
  ]);
  assert.deepEqual(
    store.getState().approvalTimeouts.map((item) => item.request_id),
    ['req-2', 'req-1'],
    'a closed timeout must not reopen on the next API refresh',
  );
  store.dismissApprovalTimeouts();
  assert.deepEqual(store.getState().approvalTimeouts, []);
  assert.equal(toasts.length, 2, 'dismissing does not toast');
  store.applyApprovalTimeouts([
    {
      request_id: 'req-2',
      principal: 'agent-writer-2',
      capability: 'fs.write',
      risk: 'medium',
      expired_at: secondExpired,
      source: 'decide',
    },
  ]);
  assert.deepEqual(store.getState().approvalTimeouts, [], 'all closed rows stay closed');

  store.applyEvent({
    seq: 13,
    id: 'ev-timeout-4',
    type: 'approval.timeout',
    ts: secondExpired + 1000,
    data: {
      request_id: 'req-4',
      principal: 'agent-coder-9',
      capability: 'shell.exec',
      risk: 'high',
      project_id: 'p-1',
      escalation: { expired_at: secondExpired + 1000, source: 'sweep' },
    },
  });
  state = store.getState();
  assert.deepEqual(state.approvalTimeouts.map((item) => item.request_id), ['req-4']);
  assert.equal(toasts.length, 3);
  assert.equal(win.timersWithDelay(300) >= 1, true, 'approval.timeout still schedules a snapshot refresh');
});

test('patrol heartbeat visibility hides only autonomy.patrol.* events', async () => {
  const store = await freshStore();
  const row = (type) => store.toEventRow({ id: `ev-${type}`, seq: 1, type, ts: 100, data: {} });

  assert.equal(store.isPatrolHeartbeat('autonomy.patrol.started'), true);
  assert.equal(store.isPatrolHeartbeat('autonomy.patrol.completed'), true);
  assert.equal(store.isPatrolHeartbeat('autonomy.error'), false);
  assert.equal(store.isPatrolHeartbeat('lease.renewed'), false);
  assert.equal(store.isPatrolHeartbeat('project.progress'), false);

  const started = row('autonomy.patrol.started');
  const progress = row('project.progress');
  assert.equal(store.matchesPatrolVisibility(started, true), false, 'hidden by default');
  assert.equal(store.matchesPatrolVisibility(started, false), true, 'shown on demand');
  assert.equal(store.matchesPatrolVisibility(progress, true), true, 'substantive events stay visible');
});
