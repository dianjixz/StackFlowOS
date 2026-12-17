"""Guardrails for the permission-visibility UI (Agent chat, spawn, project).

User report: "现在权限部分很不明确".  The backend now exposes a read-only
``GET /api/permissions`` view (``stackflowos/permission_view.py``); these
textual tests pin that the three UI surfaces actually show it, that the data
loading degrades quietly when the endpoint is unavailable, that nothing here
writes policy, and that every new string exists in both dictionaries.

Run with::

    python3 -m pytest -q tests/test_front_permissions.py
"""

from __future__ import annotations

import re
import unittest

from tests._frontend import (
    KEYS_DIR,
    SCREENS,
    SRC,
    dictionary_module_keys,
    i18n_keys,
    literal_t_keys,
    merged_keys,
    read,
    screen_text,
    split_pair,
)

AGENTS = SCREENS / "agents"
PROJECTS = SCREENS / "projects"
CLIENT = SRC / "api" / "client.ts"
AGENTS_KEYS = KEYS_DIR / "agents.ts"
PROJECTS_KEYS = KEYS_DIR / "projects.ts"


def _dictionary_value(part: str, key: str) -> str | None:
    """Read one ``'key': 'value'`` string out of a dictionary source half."""
    match = re.search(rf"'{re.escape(key)}'\s*:\s*'([^']*)'", part)
    return match.group(1) if match else None


class FrontPermissionsTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.client = read(CLIENT)
        cls.chat = read(AGENTS / "ChatView.tsx")
        cls.spawn = read(AGENTS / "SpawnDialog.tsx")
        cls.card = read(AGENTS / "PermissionsCard.tsx")
        cls.hook = read(AGENTS / "useAgentPermissions.ts")
        cls.perm_helpers = read(AGENTS / "permissions.ts")
        cls.detail = read(PROJECTS / "ProjectDetail.tsx")
        cls.project_data = read(PROJECTS / "data.ts")
        cls.agents_text = screen_text("agents")
        cls.projects_text = screen_text("projects")
        cls.agents_zh, cls.agents_en = dictionary_module_keys(AGENTS_KEYS)
        cls.projects_zh, cls.projects_en = dictionary_module_keys(PROJECTS_KEYS)
        cls.agents_zh_part, cls.agents_en_part = split_pair(read(AGENTS_KEYS))
        cls.projects_zh_part, cls.projects_en_part = split_pair(read(PROJECTS_KEYS))
        cls.merged = merged_keys()
        cls.used_literals = literal_t_keys()

    # -- endpoint wiring -------------------------------------------------
    def test_api_client_exposes_the_read_only_permissions_endpoint(self) -> None:
        self.assertIn("getPermissions", self.client)
        self.assertIn("/api/permissions", self.client)
        block = self.client.split("getPermissions", 1)[1].split("),", 1)[0]
        self.assertIn("project_id: projectId", block)
        self.assertIn("agent_id: agentId", block)
        # It is a plain GET request (no method override / body).
        self.assertNotIn("method:", block)
        self.assertNotIn("body:", block)

    def test_permission_ui_only_reads_never_writes_policy(self) -> None:
        read_only_sources = {
            "PermissionsCard.tsx": self.card,
            "useAgentPermissions.ts": self.hook,
            "permissions.ts": self.perm_helpers,
            "SpawnDialog.tsx": self.spawn,
            "ProjectDetail.tsx": self.detail,
        }
        forbidden = ("createRule", "deleteRule", "decideApproval", "patchConfig")
        for name, source in read_only_sources.items():
            for marker in forbidden:
                self.assertNotIn(
                    marker, source,
                    f"{name} must stay read-only; found {marker}")

    # -- chat sidebar card ----------------------------------------------
    def test_chat_sidebar_renders_the_permissions_card(self) -> None:
        self.assertIn("useAgentPermissions", self.chat)
        self.assertIn("PermissionsCard", self.chat)
        self.assertIn("<PermissionsCard", self.chat)
        # The card is in the context sidebar (aside), wired to the live pending
        # count and to the approval center / settings.
        aside = self.chat.split("const aside = (", 1)[1].split(");", 1)[0]
        self.assertIn("<PermissionsCard", aside)
        self.assertIn("pending={chat.pendingApprovals.length}", aside)
        self.assertIn("onNavigateApprovals={() => navigate('approvals')}", aside)
        self.assertIn("onNavigateSettings={() => navigate('settings')}", aside)
        # Existing conversation behavior is untouched.
        self.assertIn("useAgentChat(agentId)", self.chat)
        self.assertIn("void chat.reload();", self.chat)
        # Refresh also refreshes the permission card.
        self.assertIn("void permissions.reload();", self.chat)

    def test_permissions_card_shows_tools_access_and_pending(self) -> None:
        for marker in (
            "agents.perms.title",
            "agents.perms.role_tools",
            "agents.perms.auto_allow",
            "agents.perms.needs_approval",
            "agents.perms.blocked",
            "agents.perms.project",
            "agents.perms.read_only_badge",
            "agents.perms.writable_badge",
            "agents.perms.readonly_blocked",
            "agents.perms.readonly_note",
            "agents.perms.writable_note",
            "agents.perms.pending",
            "agents.perms.pending.count",
            "agents.perms.pending.none",
            "agents.perms.open_approvals",
            "agents.perms.open_settings",
            "splitRoleTools",
            "workspaceModeLabel",
        ):
            self.assertIn(marker, self.card, f"permissions card lost {marker}")
        # Role tool split: automatic low-risk tools vs those needing approval.
        self.assertIn("auto_allow", self.perm_helpers)
        self.assertIn("needs_approval", self.perm_helpers)
        self.assertIn("unsupported", self.perm_helpers)
        # The two jump targets are wired in the card itself.
        self.assertIn("ShieldCheckIcon", self.card)
        self.assertIn("Cog6ToothIcon", self.card)
        self.assertIn("onNavigateApprovals", self.card)
        self.assertIn("onNavigateSettings", self.card)

    def test_agent_permissions_fetch_is_separate_and_degrades_quietly(
            self) -> None:
        self.assertIn("api.getPermissions({ agentId })", self.hook)
        self.assertIn("normalizePermissions", self.hook)
        self.assertIn("console.warn", self.hook)
        self.assertIn("setError(", self.hook)
        # A failed permission fetch must not toast, throw or block the thread.
        self.assertNotIn("toastError", self.hook)
        self.assertNotIn("toast(", self.hook)
        self.assertNotIn("throw ", self.hook)
        # The card is always rendered in the sidebar (not gated on data), and
        # it carries a calm unavailable state for both error and loading.
        self.assertIn("agents.perms.unavailable", self.card)
        self.assertIn("agents.perms.loading", self.card)
        self.assertIn("error", self.card)
        self.assertIn("loading", self.card)
        self.assertNotIn("toastError", self.card)
        self.assertNotIn("throw ", self.card)
        # Existing chat request path stays independent.
        self.assertIn("getAgentChat", self.client)

    # -- spawn dialog ----------------------------------------------------
    def test_spawn_dialog_shows_role_permissions_after_choosing_a_role(
            self) -> None:
        for marker in (
            "api.getPermissions",
            "normalizePermissions",
            "agents.spawn.perms.title",
            "agents.spawn.perms.loading",
            "agents.spawn.perms.unavailable",
            "agents.spawn.perms.project_hint",
            "agents.spawn.perms.project_loading",
            "agents.spawn.perms.readonly.title",
            "agents.spawn.perms.readonly.text",
            "agents.spawn.perms.readonly.refused",
            "agents.spawn.perms.writable",
            "roleInfo.summary.auto_allow",
            "roleInfo.summary.needs_approval",
            "actionRows",
            "outcomeLabel",
            "outcomeVariant",
        ):
            self.assertIn(marker, self.spawn, f"spawn dialog lost {marker}")
        # Summary appears only once a role is picked, and follows the project
        # selection (the endpoint is refetched when projectId changes).
        self.assertIn("role ? (", self.spawn)
        self.assertIn("api.getPermissions({ projectId: projectId || '' })",
                      self.spawn)
        self.assertIn("[isOpen, projectId]", self.spawn)
        self.assertIn("projectInfo.read_only", self.spawn)
        self.assertIn("projectInfo && !projectInfo.read_only", self.spawn)
        # A failed permission fetch must not block dispatch (no error toast).
        catch_block = self.spawn.split("could not load permission summary", 1)[1]
        self.assertIn("console.warn", self.spawn)
        self.assertIn("setPermissionsError", catch_block)
        self.assertNotIn("toastError", catch_block.split("finally", 1)[0])

    # -- project detail --------------------------------------------------
    def test_project_detail_has_agent_permissions_section(self) -> None:
        for marker in (
            "api.getPermissions({ projectId: id })",
            "normalizeProjectPermissions",
            "prj.perms.title",
            "prj.perms.hint",
            "prj.perms.access.title",
            "prj.perms.mode.writable",
            "prj.perms.mode.readonly",
            "prj.perms.readonly.title",
            "prj.perms.readonly.attached_ro",
            "prj.perms.readonly.archived",
            "prj.perms.readonly.refused",
            "prj.perms.writable.managed",
            "prj.perms.writable.attached_rw",
            "prj.perms.defaults.title",
            "prj.perms.defaults.summary",
            "prj.perms.defaults.blocked",
            "permissionOutcomeKey",
            "prj.perms.rules.title",
            "prj.perms.rules.empty",
            "prj.perms.rules.open",
            "prj.perms.capabilities.title",
            "prj.perms.capabilities.hint",
            "prj.perms.settings.open",
            "prj.perms.loading",
            "prj.perms.unavailable",
            "permissionsSection",
        ):
            self.assertIn(marker, self.detail, f"project detail lost {marker}")
        # The section is actually rendered in the page content (before the
        # agents list) and refreshes with the rest of the screen.
        self.assertIn("{permissionsSection}", self.detail)
        self.assertIn("loadPermissions(true)", self.detail)
        # Links to the approval-rules page and security settings.
        self.assertIn("navigate('approvals')", self.detail)
        self.assertIn("navigate('settings')", self.detail)

    def test_project_detail_explains_attached_ro_and_still_needs_approval(
            self) -> None:
        # attached-ro / archived projects explicitly say agents are read-only
        # and that writes + shell are refused without an approval prompt.
        self.assertIn("prj.perms.readonly.attached_ro", self.detail)
        self.assertIn("prj.perms.readonly.archived", self.detail)
        self.assertIn("agentReadOnlyReason", self.detail)
        self.assertIn("agentWritable", self.detail)
        self.assertIn("attached-ro", self.detail)
        self.assertIn("read_only_reason", self.project_data)
        # "Still needs approval" list is derived from capabilities that have
        # agent tools and are not auto-allowed.
        self.assertIn("!cap.auto_allow", self.detail)
        self.assertIn("cap.tools.length > 0", self.detail)
        self.assertIn("approvalCapabilities", self.detail)
        # The backend supplies the capability/rule data the UI renders.
        self.assertIn("allow_rules", self.project_data)
        self.assertIn("deny_rules", self.project_data)
        self.assertIn("blocked_tools", self.project_data)
        self.assertIn("workspace_writable", self.project_data)
        # Unregistered capabilities are surfaced rather than hidden.
        self.assertIn("prj.perms.unregistered.title", self.detail)
        self.assertIn("unregistered_capabilities", self.project_data)

    def test_permissions_load_failures_degrade_without_toasts(self) -> None:
        self.assertIn("console.warn('[projects] could not load agent permissions'",
                      self.detail)
        # ProjectDetail's permission loader catches and never toasts on error.
        loader = self.detail.split("const loadPermissions =", 1)[1]
        loader = loader.split("useEffect", 1)[0]
        self.assertIn("catch", loader)
        self.assertNotIn("toastError", loader)
        self.assertNotIn("toast(", loader)
        self.assertIn("prj.perms.loading", self.detail)
        self.assertIn("prj.perms.unavailable", self.detail)
        # The data normaliser refuses malformed payloads so the screen falls
        # back to project-card facts instead of crashing.
        self.assertIn("if (!Array.isArray(data.roles)", self.project_data)
        self.assertIn("return null", self.project_data)

    # -- normalisation helpers ------------------------------------------
    def test_permission_payload_normalisers_exist(self) -> None:
        for marker in (
            "normalizePermissions",
            "normalizeProject",
            "normalizeAgent",
            "normalizeApproval",
            "normalizeEvent",
            "normalizeRuleLite",
            "splitRoleTools",
            "actionRows",
            "workspaceModeLabel",
            "projectRuleCounts",
        ):
            self.assertIn(marker, self.perm_helpers, f"agents permissions helper lost {marker}")
        for marker in (
            "normalizeProjectPermissions",
            "normalizePermissionRule",
            "normalizePermissionCapability",
        ):
            self.assertIn(marker, self.project_data,
                          f"projects permission normaliser lost {marker}")
        # Keys the UI relies on are preserved from the wire contract.
        for field in (
            "default_outcome",
            "auto_allow",
            "needs_approval",
            "blocked_by_config",
            "blocked_in_read_only",
            "workspace_mode",
            "read_only_reason",
            "workspace_writable",
            "blocked_tools",
            "rule_counts",
            "allow_rules",
            "deny_rules",
        ):
            self.assertIn(field, self.perm_helpers + self.project_data)
        # Rule-count summary prefers project.rule_counts and falls back to
        # rules[] when the backend omitted the summary.
        self.assertIn("view.project.rule_counts", self.perm_helpers)
        self.assertIn("rule.effect === 'allow'", self.perm_helpers)
        self.assertIn("rule.effect === 'deny'", self.perm_helpers)

    # -- task-6: rule coverage vs default policy -------------------------
    def test_project_capabilities_show_rule_coverage_and_default_scope(
            self) -> None:
        # The capability list must render per-capability rule coverage, not
        # only the default outcome.
        for marker in (
            "cap.allow_rules",
            "cap.deny_rules",
            "capabilityDefaultKey",
            "prj.perms.capabilities.allow_rules",
            "prj.perms.capabilities.deny_rules",
            "prj.perms.capabilities.covered_allow",
            "prj.perms.capabilities.default_ask",
            "prj.perms.capabilities.default_deny",
            "prj.perms.capabilities.default_blocked",
            "!cap.auto_allow || cap.deny_rules > 0",
            "readOnlyRefused",
        ):
            self.assertIn(marker, self.detail, f"capability coverage view lost {marker}")
        # A capability with allow rules keeps its default next to coverage;
        # deny rules are shown too.
        self.assertIn("cap.allow_rules > 0 ?", self.detail)
        self.assertIn("cap.deny_rules > 0 ?", self.detail)
        self.assertIn("covered_allow", self.detail)
        self.assertIn("defaultText", self.detail)
        # Read-only refusal still wins over default/rule badges.
        self.assertIn("readOnlyRefused ? (", self.detail)
        self.assertIn("prj.perms.readonly.refused", self.detail)
        # Wiring from the payload to the cap entries.
        self.assertIn("allow_rules", self.project_data)
        self.assertIn("deny_rules", self.project_data)

        # Hint explains that "default" means "when no rule matched" and that
        # rules match by principal + scope; zh and en both say it.
        zh_hint = _dictionary_value(
            self.projects_zh_part, "prj.perms.capabilities.hint") or ""
        en_hint = _dictionary_value(
            self.projects_en_part, "prj.perms.capabilities.hint") or ""
        for phrase in ("默认", "未命中", "主体", "范围", "放行规则"):
            self.assertIn(phrase, zh_hint, f"zh hint missing {phrase}")
        for phrase in ("Default", "no rule matches", "principal and scope",
                       "allow-rule"):
            self.assertIn(phrase, en_hint, f"en hint missing {phrase}")
        zh_title = _dictionary_value(
            self.projects_zh_part, "prj.perms.capabilities.title") or ""
        en_title = _dictionary_value(
            self.projects_en_part, "prj.perms.capabilities.title") or ""
        self.assertNotIn("仍需人工审批", zh_title)
        self.assertIn("规则", zh_title)
        self.assertIn("rule coverage", en_title)
        # Count templates carry the placeholder and both languages differ.
        for key in ("allow_rules", "deny_rules", "covered_allow"):
            zh_val = _dictionary_value(
                self.projects_zh_part, f"prj.perms.capabilities.{key}")
            en_val = _dictionary_value(
                self.projects_en_part, f"prj.perms.capabilities.{key}")
            self.assertTrue(zh_val and en_val, f"{key} has no value")
            self.assertIn("{n}", zh_val)
            self.assertIn("{n}", en_val)
            self.assertNotEqual(zh_val, en_val, f"{key} not translated")

    def test_permissions_card_explains_default_policy_vs_project_rules(
            self) -> None:
        for marker in (
            "projectRuleCounts",
            "ruleCounts",
            "agents.perms.rules_note",
            "agents.perms.rules_none",
            "agents.perms.rules_readonly_note",
            "ruleCounts.total > 0",
            "ruleCounts.allow",
            "ruleCounts.deny",
            "project?.read_only",
        ):
            self.assertIn(marker, self.card, f"permissions card lost rule note {marker}")
        # The note renders only when project rule context exists (quiet
        # degrade when the permission request failed / no project).
        self.assertIn("{ruleCounts ? (", self.card)
        # Existing jump buttons remain available.
        self.assertIn("agents.perms.open_approvals", self.card)
        self.assertIn("agents.perms.open_settings", self.card)
        # Two-way binding from the payload: project.rule_counts preferred,
        # rules[] used as fallback.
        self.assertIn("project.rule_counts", self.perm_helpers)
        self.assertIn("Array.isArray(view.rules)", self.perm_helpers)
        zh_note = _dictionary_value(
            self.agents_zh_part, "agents.perms.rules_note") or ""
        en_note = _dictionary_value(
            self.agents_en_part, "agents.perms.rules_note") or ""
        for phrase in ("默认策略", "放行规则", "拒绝规则", "主体", "范围"):
            self.assertIn(phrase, zh_note, f"zh rules note missing {phrase}")
        for phrase in ("default policy", "allow rule", "deny rule",
                       "principal/scope"):
            self.assertIn(phrase, en_note, f"en rules note missing {phrase}")
        self.assertIn("{allow}", zh_note)
        self.assertIn("{deny}", zh_note)
        self.assertNotEqual(zh_note, en_note)
        zh_none = _dictionary_value(
            self.agents_zh_part, "agents.perms.rules_none") or ""
        en_none = _dictionary_value(
            self.agents_en_part, "agents.perms.rules_none") or ""
        self.assertIn("暂无", zh_none)
        self.assertIn("no active allow rules", en_none)
        # Read-only context must not promise "may auto-allow": writes/shell win.
        zh_ro = _dictionary_value(
            self.agents_zh_part, "agents.perms.rules_readonly_note") or ""
        en_ro = _dictionary_value(
            self.agents_en_part, "agents.perms.rules_readonly_note") or ""
        self.assertIn("只读", zh_ro)
        self.assertIn("拒绝", zh_ro)
        self.assertIn("read-only", en_ro)
        self.assertIn("refused", en_ro)
        self.assertIn("{allow}", zh_ro)
        self.assertIn("{deny}", zh_ro)

    def test_spawn_dialog_shows_project_rule_summary_and_degrades(
            self) -> None:
        for marker in (
            "projectRuleCounts",
            "ruleCounts",
            "agents.spawn.perms.rules",
            "agents.spawn.perms.rules_none",
            "agents.spawn.perms.rules_readonly",
            "ruleCounts.total > 0",
            "projectInfo?.read_only",
            "projectInfo ? projectRuleCounts(permissions) : null",
        ):
            self.assertIn(marker, self.spawn,
                          f"spawn dialog lost rule summary {marker}")
        # Only shown once a project's permission payload is available; a failed
        # fetch leaves ruleCounts null and renders nothing (quiet degrade).
        self.assertIn("{ruleCounts ? (", self.spawn)
        # Role summary now says "default" so the rule note has context.
        zh_summary = _dictionary_value(
            self.agents_zh_part, "agents.perms.role_summary") or ""
        en_summary = _dictionary_value(
            self.agents_en_part, "agents.perms.role_summary") or ""
        self.assertIn("默认", zh_summary)
        self.assertIn("Default", en_summary)
        for key in ("agents.spawn.perms.rules", "agents.spawn.perms.rules_none"):
            zh_val = _dictionary_value(self.agents_zh_part, key) or ""
            en_val = _dictionary_value(self.agents_en_part, key) or ""
            self.assertTrue(zh_val and en_val, f"{key} has no value")
            self.assertNotEqual(zh_val, en_val, f"{key} not translated")
        rules_zh = _dictionary_value(
            self.agents_zh_part, "agents.spawn.perms.rules") or ""
        self.assertIn("{allow}", rules_zh)
        self.assertIn("{deny}", rules_zh)
        self.assertIn("主体", rules_zh)
        self.assertIn("范围", rules_zh)
        ro_zh = _dictionary_value(
            self.agents_zh_part, "agents.spawn.perms.rules_readonly") or ""
        ro_en = _dictionary_value(
            self.agents_en_part, "agents.spawn.perms.rules_readonly") or ""
        self.assertIn("只读", ro_zh)
        self.assertIn("拒绝", ro_zh)
        self.assertIn("read-only", ro_en)
        self.assertIn("{allow}", ro_zh)
        self.assertIn("{deny}", ro_zh)
        self.assertNotEqual(ro_zh, ro_en)

    # -- i18n ------------------------------------------------------------
    def test_agents_permission_keys_exist_in_both_languages_and_are_used(
            self) -> None:
        perm_keys = {key for key in self.agents_zh if key.startswith("agents.perms.")}
        spawn_keys = {key for key in self.agents_zh
                      if key.startswith("agents.spawn.perms.")}
        self.assertGreaterEqual(len(perm_keys), 30)
        self.assertGreaterEqual(len(spawn_keys), 7)
        self.assertEqual(sorted(self.agents_zh ^ self.agents_en), [])
        for key in perm_keys | spawn_keys:
            self.assertIn(key, self.agents_en, f"{key} missing from agents en")
            self.assertIn(key, self.agents_text,
                          f"{key} is defined but never used by the agents screen")
        # Critical user-facing strings (both languages).
        for key in (
            "agents.perms.title",
            "agents.perms.role_tools",
            "agents.perms.auto_allow",
            "agents.perms.needs_approval",
            "agents.perms.readonly_note",
            "agents.perms.pending.count",
            "agents.perms.open_approvals",
            "agents.spawn.perms.title",
            "agents.spawn.perms.readonly.text",
            "agents.spawn.perms.writable",
        ):
            self.assertIn(key, self.agents_zh)
            self.assertIn(key, self.agents_en)
        # The English dictionary must not silently reuse Chinese text.
        for key in ("agents.perms.title", "agents.perms.auto_allow",
                    "agents.spawn.perms.title"):
            zh_text = _dictionary_value(self.agents_zh_part, key)
            en_text = _dictionary_value(self.agents_en_part, key)
            self.assertTrue(zh_text and en_text, f"{key} has no value")
            self.assertNotEqual(zh_text, en_text, f"{key} not translated")

    def test_projects_permission_keys_exist_in_both_languages_and_are_used(
            self) -> None:
        perm_keys = {key for key in self.projects_zh if key.startswith("prj.perms.")}
        self.assertGreaterEqual(len(perm_keys), 30)
        self.assertEqual(sorted(self.projects_zh ^ self.projects_en), [])
        for key in perm_keys:
            self.assertIn(key, self.projects_en, f"{key} missing from projects en")
            self.assertIn(key, self.projects_text,
                          f"{key} is defined but never used by the projects screen")
        for key in (
            "prj.perms.title",
            "prj.perms.readonly.attached_ro",
            "prj.perms.rules.empty",
            "prj.perms.capabilities.title",
            "prj.perms.capabilities.hint",
            "prj.perms.defaults.summary",
            "prj.perms.rules.open",
            "prj.perms.settings.open",
        ):
            self.assertIn(key, self.projects_zh)
            self.assertIn(key, self.projects_en)
        for key in ("prj.perms.title", "prj.perms.readonly.attached_ro",
                    "prj.perms.capabilities.title"):
            zh_text = _dictionary_value(self.projects_zh_part, key)
            en_text = _dictionary_value(self.projects_en_part, key)
            self.assertTrue(zh_text and en_text, f"{key} has no value")
            self.assertNotEqual(
                zh_text, en_text,
                f"{key} not translated")

    def test_every_permission_literal_t_call_resolves(self) -> None:
        relevant = set()
        for source in (self.chat, self.spawn, self.card, self.detail,
                       self.perm_helpers, self.project_data):
            relevant |= set(re.findall(r"t\(\s*'((?:agents|prj)\.perms\.[^']+)'", source))
            relevant |= set(re.findall(r"t\(\s*'((?:agents|prj)\.spawn\.perms\.[^']+)'", source))
        self.assertGreaterEqual(len(relevant), 10)
        missing = sorted(key for key in relevant if key not in self.merged)
        self.assertEqual(missing, [], f"permission t() keys without a dictionary: {missing}")

    def test_no_new_keys_file_was_added_for_permissions(self) -> None:
        # Task requires extending the existing screen dictionaries instead of
        # creating a new keys module.
        self.assertFalse((KEYS_DIR / "permissions.ts").exists())
        self.assertTrue(AGENTS_KEYS.is_file())
        self.assertTrue(PROJECTS_KEYS.is_file())
        # Existing i18n keys we added live in the agents/projects dictionaries.
        self.assertIn("agents.perms.title", i18n_keys("agents"))
        self.assertIn("prj.perms.title", i18n_keys("projects"))

    def test_all_new_permission_literals_are_known_keys(self) -> None:
        # No t('...') literal anywhere in the agents/projects screens may point
        # at an unknown dictionary entry after our edits.
        for key, paths in self.used_literals.items():
            if not key.startswith(("agents.perms.", "agents.spawn.perms.",
                                   "prj.perms.")):
                continue
            self.assertIn(key, self.merged,
                          f"{key} used in {sorted(paths)} has no dictionary entry")
            self.assertTrue(
                any("screens/agents/" in path or "screens/projects/" in path
                    for path in paths),
                f"{key} should be used by the agents/projects screens")


if __name__ == "__main__":
    unittest.main()
