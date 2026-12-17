# webui — the StackFlowOS operator console (Astryx)

The console is a React 19 single-page app built with the
[Astryx](https://github.com/meta/astryx) design system. It replaces the old
hand-written `stackflowos/webassets/{css,js}` console.

**Runtime:** the Python hub serves the *built* assets from
`stackflowos/webassets` — no Node process is needed at runtime. Node is only
needed to work on the console or to rebuild it.

## Commands

```bash
npm install                 # once
npm run dev                 # vite dev server on :5180, /api proxied to the fixture
npm test                    # node:test behavior tests (tests/*.test.mjs)
npm run typecheck           # tsc --noEmit
npm run build               # tsc -b + production build into ./dist
npm run build:assets        # build into ../stackflowos/webassets (release step)
node scripts/shot.mjs URL OUT.png [w] [h] [waitMs]   # screenshot for review
```

`npm run build:assets` skips typechecking; the release path is
`../scripts/build_webui.sh` from the repository root, which runs `tsc --noEmit`
and then `vite build --outDir ../stackflowos/webassets --emptyOutDir`. The hub
serves whatever is in `stackflowos/webassets`, so rebuilding assets is a
separate commit/step from editing `src/`.

The fixture backend is `python3 ../scripts/ui_mock.py` (port 17877). It serves
realistic in-memory data and an SSE ticker, so the console can be developed and
screenshotted without booting a hub:

```bash
# terminal 1
python3 scripts/ui_mock.py            # from the repo root
# terminal 2
cd webui && npm run dev               # http://127.0.0.1:5180/
# share review state
node scripts/shot.mjs http://127.0.0.1:5180/ /tmp/console.png
```

## Architecture

```
src/
  main.tsx            bootstrap: Astryx CSS, i18n, theme, <App/>
  App.tsx             AppShell + TopNav/SideNav, routing, 401 gate, global toasts
  api/client.ts       the only HTTP boundary (`api.*`, ApiError, `request`)
  state/store.ts      /api/state snapshot + SSE reducer + chat history merge
                      (+ useStore selectors; approval timeouts; boot snapshot-first)
  session/index.ts    identity, session list, viewer gate, 401 gate state
  i18n/               dict.json (legacy shell strings) + extra.ts (shell)
                      + keys/<screen>.ts — one dictionary file per screen
  shell/              router (hash), manifest (nav registry), theme, brand
  ui/                 Page frame, format helpers, toast bridge
  screens/<app>/      one folder per destination; default export a screen
tests/                node:test behavior tests (pi event window, store reducer)
```

The nine screens registered in `shell/manifest.ts` are `home` (chat with
multi-topic + work panel), `projects`, `agents`, `pi`, `units`, `approvals`,
`events`, `autonomy` and `settings` (five tabs: general / security / AI /
assistant / capabilities). Rules are edited inside the approvals screen.
`screens/events` hides `autonomy.patrol.*` heartbeats by default (toggleable);
the work panel filters heartbeat/`lease.renewed` noise; approvals shows a
timeout banner/toast driven by `GET /api/approvals.timeouts` and
`approval.timeout` SSE events.
See [docs/known-limitations.md](../docs/known-limitations.md) §10/§16 for the
front-end boundaries (i18n coverage, fixed dependency-graph layout, mobile
testing only in a narrow desktop viewport).

Rules that keep the tree reviewable:

* A screen only edits its own `src/screens/<app>/` folder plus
  `src/i18n/keys/<app>.ts`. Shared files are owned by the shell.
* `src/state/store.ts` must keep `bootStore()` snapshot-first: the SSE tail
  (`since=0`) can contain ephemeral `chat.delta` from background topics, so
  `chat.*` events are ignored until the first snapshot lands and topic
  switches discard pending deltas. History pages are merged by message id
  (`applyChatHistory`), never blindly replacing visible messages.
* i18n: zh is the source of truth; add the same key to `en`. Keys live in the
  screen's own dictionary file, which `i18n/index.ts` merges automatically.
* Write actions are hidden behind `useCanWrite()` (viewer role) and every
  failing action goes through `toastError()`.
* Use Astryx components and layout primitives (`Layout`, `HStack`, `VStack`,
  `Card`, `Section`, `List`, `Table`, `Dialog`, …). No raw `<div>` for layout,
  no hard-coded hex colors or px radii — use theme tokens (`var(--color-*)`,
  `var(--spacing-*)`, `var(--radius-*)`).
* Prefer tokens/classes over inline styles. The hub's CSP allows inline
  *styles* (`style-src 'self' 'unsafe-inline'`) because the Astryx runtime
  injects one stylesheet and sets CSS variables for size/position props;
  scripts stay same-origin only (`script-src 'self'`).
