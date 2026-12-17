"""Guardrails for the pi screen's "new session" action and its i18n coverage.

2026-12-17 operator report: "项目中也无法新建会话".  The hook already exposed
``newSession()`` (``POST /api/pi/command {type:"new_session"}`` + refresh), but
the project header never rendered a button for it, and the pi dictionary carried
17 keys that no screen code referenced.

These tests pin, by reading the TypeScript sources the same way
``tests/_frontend.py`` does:

* the header exposes "新会话" (and "停止本轮"), wired to the hook, disabled while
  the screen is loading a turn or a reset is in flight;
* ``newSession`` only clears the thread after the server accepted the command,
  then refreshes the session card;
* stale refreshes/events from the replaced session are fenced off instead of
  repainting the fresh thread;
* every pi dictionary key is actually consumed by the pi screen, and the shell
  keys (``nav.pi`` / ``app.sub.pi``) live in ``i18n/extra.ts``;
* ``/api/pi/status`` is read only after ``/api/pi/state`` (which spawns pi),
  so the first open shows the real process/PID instead of "not started yet".
"""

from __future__ import annotations

import unittest

from tests._frontend import (
    KEYS_DIR,
    SRC,
    dictionary_module_keys,
    i18n_keys,
    read,
    screen_text,
    split_pair,
)
from tests.test_front_i18n import _template_patterns

PI = SRC / "screens" / "pi"
EXTRA_TS = SRC / "i18n" / "extra.ts"
PI_KEYS_TS = KEYS_DIR / "pi.ts"
MANIFEST_TS = SRC / "shell" / "manifest.ts"

#: The keys that had no consumer before the fix (all 17 from the baseline red).
PREVIOUSLY_UNUSED = (
    'app.sub.pi',
    'nav.pi',
    'pi.action.abort',
    'pi.action.new_session',
    'pi.aside.audit.error',
    'pi.aside.audit.ok',
    'pi.cli.missing',
    'pi.empty.text',
    'pi.empty.title',
    'pi.projects.missing',
    'pi.sending',
    'pi.steer',
    'pi.thinking',
    'pi.tool.args',
    'pi.tool.output',
    'pi.ui.pending',
    'pi.ui.select',
)

#: Keys moved to the shell dictionary because only the shell manifest uses them.
SHELL_KEYS = ('nav.pi', 'app.sub.pi')


def _block(source: str, start: str, end: str) -> str:
    begin = source.index(start)
    finish = source.index(end, begin + len(start))
    return source[begin:finish]


class PiNewSessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.screen = read(PI / "index.tsx")
        cls.hook = read(PI / "usePiSession.ts")
        cls.tools = read(PI / "ToolCards.tsx")
        cls.ui_card = read(PI / "UiRequestCard.tsx")
        cls.types = read(PI / "types.ts")
        cls.events = read(PI / "eventWindow.mjs")
        cls.pi_keys_file = read(PI_KEYS_TS)
        cls.extra = read(EXTRA_TS)
        cls.manifest = read(MANIFEST_TS)
        cls.new_session = _block(
            cls.hook,
            "const newSession = useCallback",
            "const stopProcess = useCallback",
        )
        cls.refresh = _block(
            cls.hook,
            "const refresh = useCallback",
            "const refreshCore = useCallback",
        )
        cls.refresh_core = _block(
            cls.hook,
            "const refreshCore = useCallback",
            "const flush = useCallback",
        )

    # -- new session button ------------------------------------------------
    def test_header_exposes_new_session_and_abort_run(self) -> None:
        self.assertIn("label={t('pi.action.new_session')}", self.screen)
        self.assertIn("onClick={() => { void pi.newSession(); }}", self.screen)
        self.assertIn("isLoading={pi.resetting}", self.screen)
        self.assertIn(
            "isDisabled={!canWrite || pi.busy || pi.loading || pi.unsupported || pi.disabled || pi.cliMissing}",
            self.screen,
        )
        self.assertIn("tooltip={pi.busy ? t('pi.new_session.busy') : undefined}", self.screen)
        # "停止本轮" is a separate header action from "结束进程".
        self.assertIn("label={t('pi.action.abort')}", self.screen)
        self.assertIn("onClick={() => { void pi.abort(); }}", self.screen)
        self.assertIn("isDisabled={!canWrite || !pi.busy || pi.resetting}", self.screen)

    def test_new_session_clears_only_after_the_server_accepts(self) -> None:
        block = self.new_session
        accepted = block.index("await command({ type: 'new_session' })")
        cleared = block.index("setMessages([])")
        self.assertLess(accepted, cleared, "the thread must not clear before new_session succeeds")
        self.assertLess(accepted, block.index("setDraft(emptyDraft())"))
        self.assertLess(accepted, block.index("setUiRequests([])"))
        self.assertLess(accepted, block.index("await refresh()"))

        # A rejected command lands in catch (toast) without clearing the thread.
        catch = block[block.index("catch (err)"):]
        self.assertIn("toastError(err)", catch)
        self.assertNotIn("setMessages([])", catch)

    def test_runtime_status_is_read_after_state_spawns_the_process(self) -> None:
        """Opening the screen must not race ``/api/pi/status`` against the spawn.

        ``GET /api/pi/state`` is what acquires the pi process.  Reading the
        process table in the same ``Promise.all`` returned before the child was
        spawned, so the sidebar showed "not started yet" even though pi was
        already alive; a manual refresh was needed to see the PID.
        """
        refresh = self.refresh
        batch_start = refresh.index("await Promise.all([")
        batch_end = refresh.index("]);", batch_start)
        first_batch = refresh[batch_start:batch_end]
        self.assertIn("/api/pi/state", first_batch)
        self.assertIn("/api/pi/thread", first_batch)
        self.assertIn("/api/pi/models", first_batch)
        self.assertNotIn(
            "/api/pi/status",
            first_batch,
            "/api/pi/status must not race the state request that spawns pi",
        )

        runtime_at = refresh.index("request<PiStatus>('/api/pi/status')")
        self.assertGreater(
            runtime_at,
            batch_end,
            "runtime status must be fetched after the spawn-triggering batch",
        )
        self.assertLess(runtime_at, refresh.index("setStatus(runtime)"))
        self.assertIn("const runtime = await request<PiStatus>('/api/pi/status');", refresh)

    def test_new_session_fences_off_the_old_session(self) -> None:
        block = self.new_session
        self.assertIn("if (!projectId || newSessionInFlight.current) return;", block)
        self.assertIn("sessionEpoch.current += 1", block)
        self.assertIn("fullRefreshInFlight.current = null", block)
        self.assertIn("coreRefresher.current?.cancel()", block)
        self.assertIn("coreRefresher.current = createCoalescedRefresh(refreshCore", block)
        self.assertIn("pending.current = []", block)
        self.assertIn("window.clearTimeout(flushTimer.current)", block)
        self.assertIn("drainPiEvents(eventsRef.current, projectId, eventCursor.current)", block)

        # Both refresh paths drop answers that belong to the replaced session.
        for body in (self.refresh, self.refresh_core):
            self.assertIn("const epoch = sessionEpoch.current;", body)
            self.assertIn("sessionEpoch.current !== epoch", body)
        self.assertIn("existing.epoch === epoch", self.refresh)

        # The event fence itself is exercised by webui/tests/pi-event-window.test.mjs.
        self.assertIn("export function drainPiEvents(", self.events)

    def test_hook_reports_reset_and_missing_cli_states(self) -> None:
        self.assertIn("resetting: boolean;", self.hook)
        self.assertIn("cliMissing: boolean;", self.hook)
        self.assertIn("cliMissing, resetting, messages", self.hook)
        self.assertIn("err instanceof ApiError && err.status === 503", self.hook)
        self.assertIn("setCliMissing(true)", self.hook)

    # -- missing project / missing executable ------------------------------
    def test_missing_project_and_missing_cli_get_dedicated_views(self) -> None:
        self.assertIn("function PiProjectMissing", self.screen)
        self.assertIn("t('pi.projects.missing')", self.screen)
        self.assertRegex(
            self.screen,
            r"!project \|\| String\(project\.status \|\| ''\) === 'archived'",
        )
        self.assertIn("t('pi.cli.missing')", self.screen)
        self.assertIn("pi.unsupported || pi.disabled || pi.cliMissing", self.screen)

    # -- i18n consumption --------------------------------------------------
    def test_every_pi_dictionary_key_is_consumed(self) -> None:
        keys = i18n_keys("pi")
        text = screen_text("pi")
        patterns = _template_patterns(text)
        unused = sorted(
            key for key in keys
            if f"'{key}'" not in text and not any(p.match(key) for p in patterns)
        )
        self.assertEqual(unused, [], f"pi dictionary keys with no consumer: {unused}")
        self.assertGreaterEqual(len(keys), 60)
        self.assertIn("'pi.action.new_session'", text)
        self.assertIn("t('pi.ui.pending', { n: pendingUi })", text)

    def test_previously_unused_keys_are_rendered_not_deleted(self) -> None:
        text = screen_text("pi")
        zh, en = dictionary_module_keys(PI_KEYS_TS)
        for key in PREVIOUSLY_UNUSED:
            if key in SHELL_KEYS:
                continue
            self.assertIn(key, zh, f"{key} was deleted from zh instead of being used")
            self.assertIn(key, en, f"{key} was deleted from en instead of being used")
            self.assertIn(f"'{key}'", text, f"{key} is still not referenced by the pi screen")

        self.assertIn("t('pi.tool.args')", self.tools)
        self.assertIn("t('pi.tool.output')", self.tools)
        self.assertIn("t('pi.aside.audit.ok')", self.tools)
        self.assertIn("t('pi.aside.audit.error')", self.tools)
        self.assertIn("t('pi.ui.select')", self.ui_card)
        self.assertIn("t('pi.thinking')", self.screen)
        self.assertIn("t('pi.empty.title')", self.screen)
        self.assertIn("t('pi.empty.text')", self.screen)
        self.assertIn("t('pi.sending')", self.screen)
        self.assertIn("t('pi.steer')", self.screen)
        self.assertIn("export function toolArgs", self.types)

    def test_shell_navigation_keys_live_in_extra_ts(self) -> None:
        zh, en = split_pair(self.extra)
        for key in SHELL_KEYS:
            self.assertIn(f"'{key}'", zh)
            self.assertIn(f"'{key}'", en)
        pi_zh, pi_en = dictionary_module_keys(PI_KEYS_TS)
        for key in SHELL_KEYS:
            self.assertNotIn(key, pi_zh, f"{key} should live in extra.ts, not keys/pi.ts")
            self.assertNotIn(key, pi_en, f"{key} should live in extra.ts, not keys/pi.ts")
        self.assertIn("labelKey: 'nav.pi'", self.manifest)
        self.assertIn("descriptionKey: 'app.sub.pi'", self.manifest)

    def test_new_session_copy_is_localised_in_both_languages(self) -> None:
        zh, en = dictionary_module_keys(PI_KEYS_TS)
        self.assertEqual(sorted(zh ^ en), [], "pi zh/en dictionaries disagree")
        self.assertIn("pi.new_session.busy", zh)
        self.assertIn("pi.new_session.busy", en)
        self.assertIn("pi.new_session.busy", self.screen)


if __name__ == "__main__":
    unittest.main()
