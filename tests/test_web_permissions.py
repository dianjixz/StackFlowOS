"""``GET /api/permissions`` contract: visibility without changing policy.

The endpoint is a read-only projection of the existing permission machinery:

* roles + their tools (``agents/roles.py`` / ``agents/tools.py``);
* security defaults (allowlisted config fields only, never secrets);
* capability catalogue + default outcome (must agree with ``PolicyEngine``);
* active rules annotated for the requested project / agent;
* pending approvals, in-duty agent counts, and one agent's recent denials /
  approval events.

It must stay readable for ``viewer`` accounts and must not mutate rules,
approvals or the event log.

Run with::

    python3 -m pytest -q tests/test_web_permissions.py
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

from stackflowos.agents.roles import ROLES
from stackflowos.agents.tools import TOOLS
from stackflowos.app import App
from stackflowos.config import Config, default_root
from stackflowos.permission_view import (
    AGENT_EVENT_LIMIT,
    READ_ONLY_BLOCKED_TOOLS,
    SCHEMA,
    build_permission_view,
)
from stackflowos.security.capabilities import CAPABILITIES
from stackflowos.web.api import WebAPI
from stackflowos.web.auth import AdmissionDecision

REPO = default_root()

#: Values planted in the config and approval scopes; none may reach the view.
SECRET_API_KEY = "sk-secret-permissions-test-123456"
SECRET_VIEWER_DIGEST = "a" * 64
SECRET_TLS_CERT = "/etc/sfo/private-test-cert.pem"
SECRET_TLS_KEY = "/etc/sfo/private-test-key.pem"
SECRET_COMMAND = "Bearer sk-live-secret-abcdef123456"


def _make_viewer() -> AdmissionDecision:
    return AdmissionDecision.allow(authenticated=True, user="viewer",
                                   role="viewer")


def _make_operator() -> AdmissionDecision:
    return AdmissionDecision.allow(authenticated=True, user="operator",
                                   role="operator")


def _walk_keys(value) -> list[str]:
    keys: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            keys.append(str(key))
            keys.extend(_walk_keys(item))
    elif isinstance(value, (list, tuple)):
        for item in value:
            keys.extend(_walk_keys(item))
    return keys


class PermissionsApiTests(unittest.IsolatedAsyncioTestCase):
    """Default security config: low auto-allows, medium/high ask."""

    async def asyncSetUp(self) -> None:
        base = REPO / ".stackflowos" / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="perm-", dir=str(base))
        self.tmp = Path(self._tmp.name)
        cfg = Config.load(root=self.tmp, state_dir=self.tmp / "state")
        cfg = cfg.with_overrides({
            "skills": {"dirs": [], "enabled": []},
            "plugins": {"dirs": [], "enabled": []},
            "mcp": {"servers": []},
            "llm": {"api_key": SECRET_API_KEY},
            "web": {
                "users": [{"name": "viewer", "role": "viewer",
                           "token_sha256": SECRET_VIEWER_DIGEST}],
                "tls_cert": SECRET_TLS_CERT,
                "tls_key": SECRET_TLS_KEY,
            },
        })
        self.app = App(cfg)
        await self.app.start()
        self.api = WebAPI(self.app)

        self.card = await self.app.create_project(
            "权限视图", "验证权限可见性", spawn_lead=False)
        self.pid = self.card["id"]
        self.workspace = Path(self.card["workspace"])

        self.other_card = await self.app.create_project(
            "另一个项目", "过滤测试", spawn_lead=False)
        self.other_id = self.other_card["id"]
        self.other_workspace = Path(self.other_card["workspace"])

        self.external = self.tmp / "attached-src"
        self.external.mkdir()
        (self.external / "README.md").write_text("# attached\n", "utf-8")
        self.attached_card = await self.app.attach_project(
            "只读接入", str(self.external))
        self.attached_id = self.attached_card["id"]

        self.coder = self.app.supervisor.register(
            role="coder", project_id=self.pid, unit_id="perm-test-coder",
            status="working")
        self.tester = self.app.supervisor.register(
            role="tester", project_id=self.pid, unit_id="perm-test-tester",
            status="idle")
        self.architect = self.app.supervisor.register(
            role="architect", project_id=self.pid, unit_id="perm-test-arch",
            status="idle")
        self.other_agent = self.app.supervisor.register(
            role="coder", project_id=self.other_id, unit_id="perm-test-other",
            status="working")

        # Three pending requests on p-1 (two coder, one tester) and one on p-2.
        self.p_coder_shell = self.app.approvals.request(
            principal=self.coder.id, capability="shell.exec",
            scope={"project_id": self.pid, "cwd": str(self.workspace),
                   "command": "python3 -m py_compile a.py"},
            reason="compile check", project_id=self.pid)
        self.p_coder_write = self.app.approvals.request(
            principal=self.coder.id, capability="fs.write",
            scope={"project_id": self.pid,
                   "path": str(self.workspace / "out.txt"), "bytes": 3},
            reason="write output", project_id=self.pid)
        self.p_tester_net = self.app.approvals.request(
            principal=self.tester.id, capability="net.fetch",
            scope={"project_id": self.pid,
                   "url": "https://example.com/x"},
            reason="fetch docs", project_id=self.pid)
        self.p_other_shell = self.app.approvals.request(
            principal=self.other_agent.id, capability="shell.exec",
            scope={"project_id": self.other_id,
                   "cwd": str(self.other_workspace),
                   "command": "python3 -m py_compile b.py"},
            reason="other project", project_id=self.other_id)
        for request in (self.p_coder_shell, self.p_coder_write,
                        self.p_tester_net, self.p_other_shell):
            self.assertEqual(request.status, "pending")

    async def asyncTearDown(self) -> None:
        for agent in self.app.supervisor.list():
            if str(agent.unit_id or "").startswith("perm-test"):
                try:
                    self.app.supervisor.update(agent.id, {"status": "dead"})
                except Exception:
                    pass
        try:
            await self.app.stop()
        finally:
            self._tmp.cleanup()

    async def call(self, query: dict | None = None, *, auth=None):
        return await self.api.handle(
            "GET", "/api/permissions", query or {}, b"",
            auth=auth if auth is not None else _make_operator())

    async def data(self, project_id=None, agent_id=None, *, auth=None) -> dict:
        query: dict = {}
        if project_id is not None:
            query["project_id"] = project_id
        if agent_id is not None:
            query["agent_id"] = agent_id
        status, payload = await self.call(query, auth=auth)
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["ok"])
        return payload["data"]

    # -- role matrix -----------------------------------------------------
    async def test_roles_matrix_matches_roles_and_tools(self) -> None:
        data = await self.data()
        self.assertEqual(data["schema"], SCHEMA)
        self.assertIsInstance(data["generated_at"], int)
        self.assertEqual(data["filters"],
                         {"project_id": None, "agent_id": None})
        roles = data["roles"]
        self.assertEqual([role["name"] for role in roles], list(ROLES))
        by_name = {role["name"]: role for role in roles}
        for name, definition in ROLES.items():
            role = by_name[name]
            self.assertEqual(role["display"], definition.display)
            self.assertEqual(role["description"], definition.description)
            self.assertEqual(role["ephemeral"], definition.ephemeral)
            self.assertEqual(role["can_spawn"], definition.can_spawn)
            expected_tools = [item for item in definition.tools
                              if item in TOOLS]
            self.assertEqual([tool["name"] for tool in role["tools"]],
                             expected_tools)
            for tool in role["tools"]:
                spec = TOOLS[tool["name"]]
                self.assertEqual(tool["capability"], spec.capability)
                self.assertEqual(tool["risk_hint"], spec.risk_hint)
                self.assertIn(tool["default_outcome"],
                              {"allow", "ask", "deny", "invalid"})
                self.assertTrue(tool["allowed"])
                self.assertEqual(tool["auto_allow"],
                                 tool["default_outcome"] == "allow")
                self.assertEqual(tool["needs_approval"],
                                 tool["default_outcome"] == "ask")
                self.assertEqual(tool["blocked_by_config"],
                                 tool["default_outcome"] == "blocked")
                self.assertIsInstance(tool["blocked_in_read_only"], bool)

        # The role/action facts the UI depends on.
        coder = {tool["name"]: tool for tool in by_name["coder"]["tools"]}
        self.assertIn("shell.exec", coder)
        self.assertIn("fs.write", coder)
        self.assertTrue(coder["fs.read"]["auto_allow"])
        self.assertTrue(coder["fs.write"]["needs_approval"])
        self.assertTrue(coder["shell.exec"]["needs_approval"])
        self.assertTrue(coder["shell.exec"]["blocked_in_read_only"])
        architect = {tool["name"] for tool in by_name["architect"]["tools"]}
        self.assertNotIn("shell.exec", architect)
        self.assertEqual(by_name["coder"]["summary"]["actions"]["write"], "ask")
        self.assertEqual(by_name["coder"]["summary"]["actions"]["shell"], "ask")
        self.assertEqual(by_name["architect"]["summary"]["actions"]["shell"],
                         "none")
        self.assertEqual(
            by_name["coder"]["summary"]["tool_count"],
            len(by_name["coder"]["tools"]))
        self.assertEqual(
            by_name["coder"]["summary"]["auto_allow"]
            + by_name["coder"]["summary"]["needs_approval"]
            + by_name["coder"]["summary"]["denied_by_default"]
            + by_name["coder"]["summary"]["blocked_by_config"]
            + by_name["coder"]["summary"]["unsupported"],
            by_name["coder"]["summary"]["tool_count"])

        # Full tool catalogue: every tool and which roles may use it.
        catalogue = {tool["name"]: tool for tool in data["tools"]}
        self.assertEqual(set(catalogue), set(TOOLS))
        self.assertIn("coder", catalogue["shell.exec"]["roles"])
        self.assertIn("tester", catalogue["shell.exec"]["roles"])
        self.assertNotIn("architect", catalogue["shell.exec"]["roles"])
        self.assertEqual(catalogue["project.delete"]["roles"], [])
        # Every role tool is in the catalogue with that role allowed.
        for role in roles:
            for tool in role["tools"]:
                self.assertIn(role["name"], catalogue[tool["name"]]["roles"])

    async def test_default_outcomes_agree_with_policy_engine(self) -> None:
        data = await self.data()
        matrix = {entry["name"]: entry for entry in data["capabilities"]}
        self.assertEqual(set(matrix), set(CAPABILITIES))
        self.assertEqual(data["defaults"],
                         {"low": "allow", "medium": "ask", "high": "ask"})

        scopes = {
            "fs.read": {"project_id": self.pid,
                        "path": str(self.workspace / "README.md")},
            "fs.list": {"project_id": self.pid, "path": str(self.workspace)},
            "fs.write": {"project_id": self.pid,
                         "path": str(self.workspace / "x.txt"), "bytes": 1},
            "fs.delete": {"project_id": self.pid,
                          "path": str(self.workspace / "x.txt")},
            "shell.exec": {"project_id": self.pid, "cwd": str(self.workspace),
                           "command": "python3 -m py_compile x.py"},
            "net.fetch": {"project_id": self.pid,
                          "url": "https://example.com/"},
            "project.update": {"project_id": self.pid},
            "project.archive": {"project_id": self.pid},
            "project.delete": {"project_id": self.pid,
                               "purge_workspace": False},
            "project.create": {},
            "project.attach": {"path": str(self.workspace)},
            "agent.spawn": {"project_id": self.pid, "role": "coder"},
            "agent.kill": {"agent_id": self.coder.id},
            "task.manage": {"project_id": self.pid},
            "data.read": {"project_id": self.pid},
            "data.write": {"project_id": self.pid},
            "unit.control": {"work_id": "tool.0"},
            "sys.config": {"section": "security"},
            "approval.decide": {"request_id": "apr-x"},
            "llm.chat": {"model": "mock"},
            "capability.call": {"project_id": self.pid, "name": "mcp.echo",
                                "task_id": None},
        }
        self.assertEqual(set(scopes), set(CAPABILITIES))
        for name, scope in scopes.items():
            decision = self.app.policy.evaluate(
                "agent-coder-1", name, scope)
            self.assertEqual(
                matrix[name]["default_outcome"], decision.outcome,
                f"{name}: view says {matrix[name]['default_outcome']} but "
                f"policy engine says {decision.outcome} ({decision.reason})")
            self.assertEqual(matrix[name]["risk"], decision.risk,
                             f"{name}: risk mismatch")
            self.assertEqual(matrix[name]["needs_approval"],
                             decision.outcome == "ask")
            self.assertEqual(matrix[name]["auto_allow"],
                             decision.outcome == "allow")
            self.assertFalse(matrix[name]["blocked_by_config"])
            self.assertIsInstance(matrix[name]["allow_rules"], int)
            self.assertIsInstance(matrix[name]["deny_rules"], int)
            self.assertEqual(matrix[name]["allow_rules"], 0)
            self.assertEqual(matrix[name]["deny_rules"], 0)
        # Static read-only blocking flags match the worker executor.
        for name in READ_ONLY_BLOCKED_TOOLS:
            self.assertTrue(matrix[name]["blocked_in_read_only"], name)
        self.assertFalse(matrix["fs.read"]["blocked_in_read_only"])
        # Tool mapping is usable by the UI ("which tools need approval").
        self.assertEqual(matrix["shell.exec"]["tools"], ["shell.exec"])
        self.assertIn("fs.write", matrix["fs.write"]["tools"])

    # -- secrets / config allowlist --------------------------------------
    async def test_security_defaults_are_allowlisted_and_leak_no_secrets(
            self) -> None:
        data = await self.data(project_id=self.pid, agent_id=self.coder.id)
        security = data["security"]
        self.assertEqual(set(security), {
            "auto_allow_low", "medium_default", "high_default", "allow_shell",
            "allow_shell_scope", "allow_private_network", "sandbox",
            "sandbox_allow_network", "approval_ttl_s", "grant_ttl_s",
            "shell_timeout_s", "shell_max_timeout_s", "workspace_git",
            "operator",
        })
        self.assertEqual(security["allow_shell_scope"], "agents_and_operator")
        self.assertTrue(security["auto_allow_low"])
        self.assertEqual(security["medium_default"], "ask")
        self.assertEqual(security["high_default"], "ask")
        self.assertEqual(security["operator"]["shell_commands"],
                         list(self.app.config.operator.shell_commands))
        self.assertIn("python3", security["operator"]["shell_commands"])

        text = json.dumps(data, ensure_ascii=False)
        for secret in (SECRET_API_KEY, SECRET_VIEWER_DIGEST, SECRET_TLS_CERT,
                       SECRET_TLS_KEY, "api_key", "token_sha256", "tls_key"):
            self.assertNotIn(secret, text, f"secret leaked into view: {secret}")
        keys = set(_walk_keys(security))
        for forbidden in ("api_key", "token_sha256", "tls_key", "users",
                          "password", "authorization"):
            self.assertNotIn(forbidden, keys)
        # The raw config dump (which carries those fields) must not be embedded.
        self.assertNotIn("llm", data)

    async def test_approval_scope_secrets_are_redacted(self) -> None:
        request = self.app.approvals.request(
            principal=self.coder.id, capability="shell.exec",
            scope={"project_id": self.pid, "cwd": str(self.workspace),
                   "command": f'curl -H "Authorization: {SECRET_COMMAND}" '
                              "https://example.com/"},
            reason="fetch with header", project_id=self.pid)
        self.assertEqual(request.status, "pending")
        data = await self.data(project_id=self.pid, agent_id=self.coder.id)
        text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(SECRET_COMMAND, text)
        self.assertNotIn("sk-live-secret-abcdef123456", text)
        shown = [item for item in data["pending_approvals"]
                 if item["id"] == request.id]
        self.assertEqual(len(shown), 1)
        self.assertIn("***", shown[0]["scope"]["command"])
        # Preview bodies stay out of the summary view.
        self.assertNotIn("preview", shown[0])
        self.assertNotIn("preview_full", shown[0])

    # -- pending approvals / filtering -----------------------------------
    async def test_pending_approvals_filter_by_project_and_agent(self) -> None:
        # Project scope: all three p-1 requests, no p-2 request.
        data = await self.data(project_id=self.pid)
        self.assertEqual(data["pending_count"], 3)
        self.assertEqual(len(data["pending_approvals"]), 3)
        self.assertEqual({item["capability"] for item in data["pending_approvals"]},
                         {"shell.exec", "fs.write", "net.fetch"})
        self.assertTrue(all(item["project_id"] == self.pid
                            for item in data["pending_approvals"]))
        project = data["project"]
        self.assertEqual(project["pending_count"], 3)
        agents = {item["id"]: item for item in project["agents"]}
        self.assertEqual(set(agents), {self.coder.id, self.tester.id,
                                       self.architect.id})
        self.assertEqual(agents[self.coder.id]["pending_approvals"], 2)
        self.assertEqual(agents[self.tester.id]["pending_approvals"], 1)
        self.assertEqual(agents[self.architect.id]["pending_approvals"], 0)

        # Agent scope: two coder requests; project is resolved from the agent.
        data = await self.data(agent_id=self.coder.id)
        self.assertEqual(data["agent"]["pending_count"], 2)
        self.assertEqual(
            {item["principal"] for item in data["agent"]["pending_approvals"]},
            {self.coder.id})
        self.assertEqual(data["filters"]["project_id"], self.pid)
        self.assertIsNotNone(data["project"])
        self.assertEqual(data["project"]["id"], self.pid)
        self.assertEqual(data["project"]["pending_count"], 3)
        # Top-level list honours both filters (project + agent).
        self.assertEqual(data["pending_count"], 2)
        self.assertEqual({item["principal"] for item in data["pending_approvals"]},
                         {self.coder.id})

        # Other project sees only its own request/agent.
        data = await self.data(project_id=self.other_id)
        self.assertEqual(data["pending_count"], 1)
        self.assertEqual(data["pending_approvals"][0]["id"],
                         self.p_other_shell.id)
        self.assertEqual([item["id"] for item in data["project"]["agents"]],
                         [self.other_agent.id])
        self.assertEqual(
            data["project"]["agents"][0]["pending_approvals"], 1)

        # No filter: everything.
        data = await self.data()
        self.assertEqual(data["pending_count"], 4)
        self.assertIsNone(data["project"])
        self.assertIsNone(data["agent"])

        # Attached project with no agents has no pending work.
        data = await self.data(project_id=self.attached_id)
        self.assertEqual(data["pending_count"], 0)
        self.assertEqual(data["project"]["agents"], [])

    # -- attached-ro visibility ------------------------------------------
    async def test_attached_ro_explains_read_only_and_blocked_tools(
            self) -> None:
        data = await self.data(project_id=self.attached_id)
        project = data["project"]
        self.assertEqual(project["workspace_mode"], "attached-ro")
        self.assertTrue(project["external"])
        self.assertTrue(project["attached"])
        self.assertFalse(project["writable"])
        self.assertTrue(project["read_only"])
        self.assertEqual(project["read_only_reason"], "attached-ro")
        self.assertEqual(project["blocked_tools"],
                         list(READ_ONLY_BLOCKED_TOOLS))
        self.assertIn("fs.write", project["blocked_tools"])
        self.assertIn("shell.exec", project["blocked_tools"])
        self.assertTrue(project["workspace_exists"])
        self.assertTrue(project["workspace_writable"])
        self.assertEqual(project["workspace"], str(self.external.resolve()))

        # Switching to attached-rw removes the block.
        await self.app.set_project_access(self.attached_id, allow_writes=True)
        data = await self.data(project_id=self.attached_id)
        project = data["project"]
        self.assertEqual(project["workspace_mode"], "attached-rw")
        self.assertTrue(project["writable"])
        self.assertFalse(project["read_only"])
        self.assertIsNone(project["read_only_reason"])
        self.assertEqual(project["blocked_tools"], [])

        # Managed workspaces are writable; static capability flags remain.
        managed = await self.data(project_id=self.pid)
        self.assertEqual(managed["project"]["workspace_mode"], "managed")
        self.assertTrue(managed["project"]["writable"])
        self.assertFalse(managed["project"]["read_only"])
        self.assertIsNone(managed["project"]["read_only_reason"])
        self.assertEqual(managed["project"]["blocked_tools"], [])
        caps = {entry["name"]: entry for entry in managed["capabilities"]}
        self.assertTrue(caps["fs.write"]["blocked_in_read_only"])
        self.assertTrue(caps["shell.exec"]["blocked_in_read_only"])
        self.assertFalse(caps["fs.read"]["blocked_in_read_only"])

    async def test_archived_project_reports_read_only_reason(self) -> None:
        card = await self.app.create_project("归档项目", "归档测试",
                                             spawn_lead=False)
        await self.app.archive_project(card["id"])
        data = await self.data(project_id=card["id"])
        project = data["project"]
        self.assertEqual(project["status"], "archived")
        self.assertFalse(project["writable"])
        self.assertTrue(project["read_only"])
        self.assertEqual(project["read_only_reason"], "archived")
        self.assertEqual(project["blocked_tools"],
                         list(READ_ONLY_BLOCKED_TOOLS))

    # -- rules -----------------------------------------------------------
    def _add_rules(self):
        rules = {}
        rules["coder_write"] = self.app.policy.add_rule(
            effect="allow", capability="fs.write", principal="agent-coder-*",
            scope={"project_id": self.pid,
                   "path_prefix": str(self.workspace)},
            risk_max="medium", note="coder writes")
        rules["tester_deny"] = self.app.policy.add_rule(
            effect="deny", capability="shell.exec", principal="agent-tester-*",
            scope={"project_id": self.pid}, risk_max="high",
            note="tester no shell")
        rules["path_global"] = self.app.policy.add_rule(
            effect="allow", capability="fs.write", principal="*",
            scope={"path_prefix": str(self.workspace)}, risk_max="medium",
            note="workspace path")
        rules["other_project"] = self.app.policy.add_rule(
            effect="deny", capability="net.fetch", principal="*",
            scope={"project_id": self.other_id}, risk_max="medium",
            note="other project")
        rules["other_path"] = self.app.policy.add_rule(
            effect="allow", capability="fs.delete", principal="*",
            scope={"path_prefix": str(self.other_workspace)},
            risk_max="high", note="other workspace")
        rules["global_shell"] = self.app.policy.add_rule(
            effect="allow", capability="shell.exec", principal="*",
            scope={"command_regex": r"^python3 -m py_compile .*$"},
            risk_max="high", note="allow compile")
        rules["expired"] = self.app.policy.add_rule(
            effect="allow", capability="fs.write", principal="*",
            scope={"project_id": self.pid}, risk_max="high",
            expires_at=1, note="expired")
        return rules

    async def test_rules_are_annotated_and_filtered_for_project_and_agent(
            self) -> None:
        rules = self._add_rules()
        # Unfiltered: every active rule is listed (expired rules stay hidden).
        unfiltered = await self.data()
        self.assertEqual({rule["id"] for rule in unfiltered["rules"]}, {
            rules["coder_write"].id, rules["tester_deny"].id,
            rules["path_global"].id, rules["other_project"].id,
            rules["other_path"].id, rules["global_shell"].id,
        })
        self.assertEqual(unfiltered["rule_summary"],
                         {"active": 6, "relevant": 6, "allow": 4, "deny": 2,
                          "grants": 0})

        # Project p-1: project-scoped + path-overlap + global; no other
        # project, no other workspace, no expired rule.
        data = await self.data(project_id=self.pid)
        ids = {rule["id"] for rule in data["rules"]}
        self.assertEqual(ids, {
            rules["coder_write"].id, rules["tester_deny"].id,
            rules["path_global"].id, rules["global_shell"].id,
        })
        self.assertNotIn(rules["other_project"].id, ids)
        self.assertNotIn(rules["other_path"].id, ids)
        self.assertNotIn(rules["expired"].id, ids)
        self.assertEqual(data["rule_summary"],
                         {"active": 6, "relevant": 4, "allow": 3, "deny": 1,
                          "grants": 0})
        by_id = {rule["id"]: rule for rule in data["rules"]}
        self.assertTrue(by_id[rules["coder_write"].id]["relevant"])
        self.assertTrue(by_id[rules["coder_write"].id]["applies_to_project"])
        self.assertTrue(by_id[rules["coder_write"].id]["active"])
        self.assertEqual(data["project"]["rule_counts"],
                         {"allow": 3, "deny": 1, "total": 4})
        self.assertEqual(
            {rule["id"] for rule in data["project"]["allow_rules"]},
            {rules["coder_write"].id, rules["path_global"].id,
             rules["global_shell"].id})
        self.assertEqual([rule["id"] for rule in data["project"]["deny_rules"]],
                         [rules["tester_deny"].id])
        caps = {entry["name"]: entry for entry in data["capabilities"]}
        self.assertEqual(caps["fs.write"]["allow_rules"], 2)
        self.assertEqual(caps["fs.write"]["deny_rules"], 0)
        self.assertEqual(caps["shell.exec"]["allow_rules"], 1)
        self.assertEqual(caps["shell.exec"]["deny_rules"], 1)
        self.assertEqual(caps["net.fetch"]["allow_rules"], 0)
        self.assertEqual(caps["net.fetch"]["deny_rules"], 0)

        # Project p-2 sees its own project rule + path overlap + global rule.
        data = await self.data(project_id=self.other_id)
        self.assertEqual({rule["id"] for rule in data["rules"]}, {
            rules["other_project"].id, rules["other_path"].id,
            rules["global_shell"].id,
        })

        # Coder on p-1: principal match + role capability match; the tester
        # deny does not apply and the project's coder rule does.
        data = await self.data(agent_id=self.coder.id)
        self.assertEqual({rule["id"] for rule in data["rules"]}, {
            rules["coder_write"].id, rules["path_global"].id,
            rules["global_shell"].id,
        })
        by_id = {rule["id"]: rule for rule in data["rules"]}
        self.assertTrue(by_id[rules["coder_write"].id]["applies_to_agent"])
        self.assertEqual(
            {rule["id"] for rule in data["agent"]["matched_rules"]},
            {rules["coder_write"].id, rules["path_global"].id,
             rules["global_shell"].id})

        # Architect on p-1 has no shell.exec tool: the shell allow rule and the
        # tester deny are irrelevant; only the path rule remains.
        data = await self.data(agent_id=self.architect.id)
        self.assertEqual({rule["id"] for rule in data["rules"]},
                         {rules["path_global"].id})
        self.assertEqual(data["agent"]["role"], "architect")
        self.assertNotIn("shell.exec",
                         {tool["name"] for tool in data["agent"]["tools"]})

        # Tester on p-1: the principal-pinned deny applies; coder rule does not.
        data = await self.data(agent_id=self.tester.id)
        self.assertIn(rules["tester_deny"].id,
                      {rule["id"] for rule in data["rules"]})
        self.assertNotIn(rules["coder_write"].id,
                         {rule["id"] for rule in data["rules"]})

    async def test_auto_allow_capability_with_deny_rule_exposes_rule_counts(
            self) -> None:
        """A deny rule can restrict an otherwise auto-allowed capability.

        The UI lists a capability when it is non-auto *or* carries deny rules;
        that only works if the view keeps exposing per-capability counts even
        when ``default_outcome`` stays ``allow``.
        """
        deny = self.app.policy.add_rule(
            effect="deny", capability="fs.read", principal="agent-coder-*",
            scope={"project_id": self.pid}, risk_max="high",
            note="coder may not read")
        data = await self.data(project_id=self.pid)
        caps = {entry["name"]: entry for entry in data["capabilities"]}
        fs_read = caps["fs.read"]
        self.assertEqual(fs_read["risk"], "low")
        # Default (no rule) is still auto-allow...
        self.assertEqual(fs_read["default_outcome"], "allow")
        self.assertTrue(fs_read["auto_allow"])
        self.assertFalse(fs_read["needs_approval"])
        # ...but the deny rule is visible on the capability for the UI.
        self.assertEqual(fs_read["allow_rules"], 0)
        self.assertEqual(fs_read["deny_rules"], 1)
        self.assertEqual(data["rule_summary"]["deny"], 1)
        self.assertEqual(data["project"]["rule_counts"]["deny"], 1)
        self.assertEqual(
            [rule["id"] for rule in data["project"]["deny_rules"]], [deny.id])
        # Agent-scoped view also reports the relevant deny rule.
        agent_data = await self.data(agent_id=self.coder.id)
        agent_caps = {entry["name"]: entry for entry in agent_data["capabilities"]}
        self.assertEqual(agent_caps["fs.read"]["deny_rules"], 1)
        self.assertIn(deny.id, {rule["id"] for rule in agent_data["rules"]})

    async def test_grant_rule_from_approval_is_visible_and_resolves_pending(
            self) -> None:
        before = await self.data(project_id=self.pid)
        self.assertEqual(before["pending_count"], 3)
        self.assertEqual(before["rule_summary"]["grants"], 0)

        self.app.approvals.decide(
            self.p_coder_shell.id, decision="allow", mode="session",
            by="human:operator")
        after = await self.data(project_id=self.pid)
        self.assertEqual(after["pending_count"], 2)
        self.assertNotIn(self.p_coder_shell.id,
                         {item["id"] for item in after["pending_approvals"]})
        grants = [rule for rule in after["rules"]
                  if rule["source"] == "grant"]
        self.assertEqual(len(grants), 1)
        self.assertEqual(grants[0]["effect"], "allow")
        self.assertEqual(grants[0]["capability"], "shell.exec")
        self.assertEqual(grants[0]["principal"], "agent-coder-*")
        self.assertTrue(grants[0]["applies_to_project"])
        self.assertEqual(after["rule_summary"]["grants"], 1)
        self.assertGreaterEqual(after["rule_summary"]["allow"], 1)

    async def test_wildcard_capability_rules_count_for_every_capability(
            self) -> None:
        allow_all = self.app.policy.add_rule(
            effect="allow", capability="*", principal="*",
            scope={"project_id": self.pid}, risk_max="high",
            note="wildcard allow")
        deny_all = self.app.policy.add_rule(
            effect="deny", capability="*", principal="agent-coder-*",
            scope={"project_id": self.pid}, risk_max="high",
            note="wildcard deny")
        specific = self.app.policy.add_rule(
            effect="allow", capability="fs.write", principal="*",
            scope={"project_id": self.pid}, risk_max="high",
            note="fs.write only")

        for data in (await self.data(project_id=self.pid), await self.data()):
            caps = {entry["name"]: entry for entry in data["capabilities"]}
            self.assertEqual(set(caps), set(CAPABILITIES))
            for name in CAPABILITIES:
                # Both wildcard rules apply to every row; the specific
                # fs.write rule only to its own row (never double-counted).
                expected_allow = 1 + (1 if name == "fs.write" else 0)
                self.assertEqual(caps[name]["allow_rules"], expected_allow,
                                 name)
                self.assertEqual(caps[name]["deny_rules"], 1, name)
            self.assertEqual(
                {rule["id"] for rule in data["rules"]},
                {allow_all.id, deny_all.id, specific.id})

    async def test_always_approval_rule_scope_is_redacted_in_view(self) -> None:
        request = self.app.approvals.request(
            principal=self.coder.id, capability="shell.exec",
            scope={"project_id": self.pid, "cwd": str(self.workspace),
                   "command": f'curl -H "Authorization: {SECRET_COMMAND}" '
                              "https://example.com/"},
            reason="fetch with header", project_id=self.pid)
        self.assertEqual(request.status, "pending")
        pending = await self.data(project_id=self.pid, agent_id=self.coder.id)
        self.assertNotIn(SECRET_COMMAND,
                         json.dumps(pending, ensure_ascii=False))

        decided = self.app.approvals.decide(
            request.id, decision="allow", mode="always",
            by="human:operator")
        self.assertEqual(decided.status, "approved")
        self.assertTrue(decided.grant_id)
        # The standing rule keeps the raw command so policy matching still
        # works; only the permission view's copy is redacted.
        raw_rule = next(rule for rule in
                        self.app.policy.list_rules(active_only=True)
                        if rule.id == decided.grant_id)
        self.assertIn(SECRET_COMMAND, raw_rule.scope["command"])
        self.assertEqual(raw_rule.scope["project_id"], self.pid)

        data = await self.data(project_id=self.pid)
        text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn(SECRET_COMMAND, text)
        self.assertNotIn("sk-live-secret-abcdef123456", text)
        shown = next(rule for rule in data["rules"]
                     if rule["id"] == decided.grant_id)
        self.assertIn("***", shown["scope"]["command"])
        self.assertEqual(shown["scope"]["project_id"], self.pid)
        self.assertTrue(shown["applies_to_project"])
        self.assertTrue(shown["relevant"])
        # Project payload and unfiltered view carry the redacted copy too.
        project_rule = next(rule for rule in data["project"]["allow_rules"]
                            if rule["id"] == decided.grant_id)
        self.assertIn("***", project_rule["scope"]["command"])
        unfiltered = await self.data()
        self.assertNotIn(SECRET_COMMAND,
                         json.dumps(unfiltered, ensure_ascii=False))

    # -- agent view / recent events --------------------------------------
    async def test_agent_view_tools_pending_and_recent_events(self) -> None:
        # A denied tool call carrying a secret in both preview and reason.
        self.app.eventlog.append("tool.denied", {
            "tool": "shell.exec",
            "capability": "shell.exec",
            "agent_id": self.coder.id,
            "request_id": "apr-denied-1",
            "reason": f"denied by rule r-1; Authorization: {SECRET_COMMAND}",
            "preview": f"$ curl -H 'Authorization: {SECRET_COMMAND}'",
        }, source=self.coder.id, project_id=self.pid)
        self.app.eventlog.append("capability.pending", {
            "tool": "mcp.echo",
            "provider": "mcp.demo",
            "principal": self.coder.id,
            "approval_id": "apr-cap-1",
            "status": "pending",
            "reason": "capability approval pending",
        }, source="sys", project_id=self.pid)
        # Events for another agent must not leak into the coder's timeline.
        self.app.eventlog.append("tool.denied", {
            "tool": "net.fetch",
            "capability": "net.fetch",
            "agent_id": self.tester.id,
            "reason": "tester-only denial",
        }, source=self.tester.id, project_id=self.pid)
        self.app.eventlog.append("approval.decided", {
            "request_id": "apr-tester-1",
            "principal": self.tester.id,
            "capability": "net.fetch",
            "decision": "deny",
            "status": "denied",
        }, source="sys", project_id=self.pid)

        data = await self.data(agent_id=self.coder.id)
        agent = data["agent"]
        self.assertEqual(agent["id"], self.coder.id)
        self.assertEqual(agent["role"], "coder")
        self.assertEqual(agent["role_display"], ROLES["coder"].display)
        self.assertEqual(agent["display_name"], self.coder.display_name)
        self.assertEqual(agent["principal"], self.coder.id)
        self.assertEqual(agent["status"], "working")
        self.assertEqual(agent["project_id"], self.pid)
        role = next(item for item in data["roles"]
                    if item["name"] == "coder")
        self.assertEqual([tool["name"] for tool in agent["tools"]],
                         [tool["name"] for tool in role["tools"]])
        self.assertEqual(agent["tool_summary"], role["summary"])
        # p-1 is a managed workspace: writable.
        self.assertTrue(agent["writable"])
        self.assertFalse(agent["read_only"])
        self.assertEqual(agent["pending_count"], 2)

        events = agent["recent_events"]
        self.assertLessEqual(len(events), AGENT_EVENT_LIMIT)
        kinds = {event["kind"] for event in events}
        self.assertIn("denied", kinds)
        self.assertIn("approval_requested", kinds)
        self.assertIn("capability_pending", kinds)
        # Tester events are excluded.
        self.assertFalse(any(event.get("principal") == self.tester.id
                             for event in events))
        self.assertFalse(any(event["type"] == "approval.decided"
                             for event in events))
        # Newest first.
        seqs = [event["seq"] for event in events]
        self.assertEqual(seqs, sorted(seqs, reverse=True))
        denied = next(event for event in events
                      if event["kind"] == "denied")
        self.assertEqual(denied["tool"], "shell.exec")
        self.assertEqual(denied["request_id"], "apr-denied-1")
        self.assertIsNone(denied.get("preview"))
        self.assertNotIn("preview", denied)
        self.assertIn("***", denied["reason"])
        pending_cap = next(event for event in events
                           if event["kind"] == "capability_pending")
        self.assertEqual(pending_cap["request_id"], "apr-cap-1")
        self.assertEqual(pending_cap["capability"], None)
        self.assertEqual(pending_cap["tool"], "mcp.echo")
        self.assertEqual(pending_cap["reason"],
                         "capability approval pending")

        text = json.dumps(data, ensure_ascii=False)
        self.assertNotIn("sk-live-secret-abcdef123456", text)
        self.assertNotIn("tester-only denial", text)

    async def test_recent_events_respect_the_limit(self) -> None:
        for index in range(AGENT_EVENT_LIMIT + 6):
            self.app.eventlog.append("tool.denied", {
                "tool": "fs.write",
                "capability": "fs.write",
                "agent_id": self.coder.id,
                "reason": f"rule denied #{index}",
            }, source=self.coder.id, project_id=self.pid)
        data = await self.data(agent_id=self.coder.id)
        events = data["agent"]["recent_events"]
        self.assertEqual(len(events), AGENT_EVENT_LIMIT)
        self.assertTrue(all(event["kind"] == "denied" for event in events))
        self.assertTrue(all(event["reason"].startswith("rule denied #")
                            for event in events))
        seqs = [event["seq"] for event in events]
        self.assertEqual(seqs, sorted(seqs, reverse=True))
        # The newest appended event is present; the oldest is trimmed.
        newest = self.app.eventlog.last_seq
        self.assertEqual(seqs[0], newest)

    # -- parameters / auth / read-only -----------------------------------
    async def test_bad_parameters_unknown_ids_and_viewer_access(self) -> None:
        # Bad id formats are 400, unknown ids are 404.
        status, payload = await self.call({"project_id": "../etc"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "VALIDATION")
        status, payload = await self.call({"agent_id": "../x"})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "BAD_REQUEST")
        status, payload = await self.call({"agent_id": "agent with space"})
        self.assertEqual(status, 400)
        status, payload = await self.call({"project_id": "p-does-not-exist"})
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "NOT_FOUND")
        status, payload = await self.call({"agent_id": "agent-nobody-9"})
        self.assertEqual(status, 404)
        self.assertEqual(payload["error"]["code"], "NOT_FOUND")
        # Mismatched project/agent is a client error, not a silent empty view.
        status, payload = await self.call({"project_id": self.other_id,
                                           "agent_id": self.coder.id})
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"]["code"], "BAD_REQUEST")

        # Viewer can read; empty/blank ids are treated as absent filters.
        for auth in (_make_viewer(), _make_operator()):
            status, payload = await self.call(
                {"project_id": self.pid, "agent_id": self.coder.id},
                auth=auth)
            self.assertEqual(status, 200, payload)
            self.assertEqual(payload["data"]["schema"], SCHEMA)
        status, payload = await self.call({"project_id": "", "agent_id": " "},
                                          auth=_make_viewer())
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["data"]["filters"],
                         {"project_id": None, "agent_id": None})

    async def test_endpoint_is_read_only(self) -> None:
        rules_before = [rule.id for rule in
                        self.app.policy.list_rules(active_only=False)]
        pending_before = [item.id for item in
                          self.app.approvals.list(status="pending")]
        agents_before = [agent.id for agent in self.app.supervisor.list()]
        seq_before = self.app.eventlog.last_seq

        await self.data(project_id=self.pid, agent_id=self.coder.id)
        await self.data(project_id=self.attached_id)
        await self.data(agent_id=self.tester.id)

        self.assertEqual(
            [rule.id for rule in self.app.policy.list_rules(active_only=False)],
            rules_before)
        self.assertEqual(
            [item.id for item in self.app.approvals.list(status="pending")],
            pending_before)
        self.assertEqual(
            [agent.id for agent in self.app.supervisor.list()], agents_before)
        self.assertEqual(self.app.eventlog.last_seq, seq_before)

    async def test_build_permission_view_directly_accepts_now(self) -> None:
        # The pure builder is importable without the web layer and accepts a
        # fixed clock for deterministic age/expiry numbers.
        data = build_permission_view(
            self.app, project_id=self.pid,
            agent_id=self.coder.id, now_ms=1_700_000_000_000)
        self.assertEqual(data["generated_at"], 1_700_000_000_000)
        self.assertEqual(data["schema"], SCHEMA)
        for approval in data["pending_approvals"]:
            self.assertIsInstance(approval["age_ms"], int)
            self.assertGreaterEqual(approval["age_ms"], 0)


class PermissionsStrictConfigTests(unittest.IsolatedAsyncioTestCase):
    """Strict defaults: no auto-allow, medium/high default deny, no shell."""

    async def asyncSetUp(self) -> None:
        base = REPO / ".stackflowos" / "tmp"
        base.mkdir(parents=True, exist_ok=True)
        self._tmp = tempfile.TemporaryDirectory(prefix="perm-strict-",
                                                dir=str(base))
        self.tmp = Path(self._tmp.name)
        cfg = Config.load(root=self.tmp, state_dir=self.tmp / "state")
        cfg = cfg.with_overrides({
            "skills": {"dirs": [], "enabled": []},
            "plugins": {"dirs": [], "enabled": []},
            "mcp": {"servers": []},
            "security": {
                "auto_allow_low": False,
                "medium_default": "deny",
                "high_default": "deny",
                "allow_shell": False,
                "sandbox": "bwrap",
                "sandbox_allow_network": True,
            },
            "operator": {
                "shell_commands": ["git", "pytest"],
                "max_tool_steps": 4,
                "repeat_call_limit": 2,
            },
        })
        self.app = App(cfg)
        await self.app.start()
        self.api = WebAPI(self.app)
        self.card = await self.app.create_project(
            "严格策略", "验证默认值读取", spawn_lead=False)
        self.pid = self.card["id"]

    async def asyncTearDown(self) -> None:
        try:
            await self.app.stop()
        finally:
            self._tmp.cleanup()

    async def test_strict_defaults_are_reflected_and_consistent(self) -> None:
        status, payload = await self.api.handle(
            "GET", "/api/permissions", {"project_id": self.pid}, b"",
            auth=_make_operator())
        self.assertEqual(status, 200, payload)
        data = payload["data"]
        security = data["security"]
        self.assertFalse(security["auto_allow_low"])
        self.assertEqual(security["medium_default"], "deny")
        self.assertEqual(security["high_default"], "deny")
        self.assertFalse(security["allow_shell"])
        self.assertEqual(security["allow_shell_scope"], "agents_and_operator")
        self.assertEqual(security["sandbox"], "bwrap")
        self.assertTrue(security["sandbox_allow_network"])
        self.assertEqual(security["operator"]["shell_commands"],
                         ["git", "pytest"])
        self.assertEqual(security["operator"]["max_tool_steps"], 4)
        self.assertEqual(security["operator"]["repeat_call_limit"], 2)
        self.assertEqual(data["defaults"],
                         {"low": "ask", "medium": "deny", "high": "deny"})

        caps = {entry["name"]: entry for entry in data["capabilities"]}
        self.assertEqual(caps["fs.read"]["default_outcome"], "ask")
        self.assertEqual(caps["fs.write"]["default_outcome"], "deny")
        # allow_shell=false is a hard config block (ToolExecutor refuses
        # before policy), so shell.exec is "blocked", not just denied.
        self.assertEqual(caps["shell.exec"]["default_outcome"], "blocked")
        self.assertTrue(caps["shell.exec"]["blocked_by_config"])
        self.assertTrue(caps["fs.read"]["needs_approval"])
        self.assertTrue(caps["fs.write"]["denied_by_default"])
        self.assertFalse(caps["shell.exec"]["needs_approval"])
        self.assertFalse(caps["shell.exec"]["denied_by_default"])

        roles = {role["name"]: role for role in data["roles"]}
        coder = {tool["name"]: tool for tool in roles["coder"]["tools"]}
        # Low-risk read is not auto-allowed when auto_allow_low is off.
        self.assertEqual(coder["fs.read"]["default_outcome"], "ask")
        self.assertTrue(coder["fs.read"]["needs_approval"])
        self.assertEqual(coder["fs.write"]["default_outcome"], "deny")
        self.assertEqual(coder["shell.exec"]["default_outcome"], "blocked")
        self.assertTrue(coder["shell.exec"]["blocked_by_config"])
        self.assertEqual(roles["coder"]["summary"]["auto_allow"], 0)
        self.assertEqual(roles["coder"]["summary"]["blocked_by_config"], 1)
        # The action summary exposes the config block as "blocked", so the
        # spawn dialog does not promise an approval that will never happen.
        self.assertEqual(roles["coder"]["summary"]["actions"]["shell"],
                         "blocked")
        summary = roles["coder"]["summary"]
        self.assertEqual(
            summary["auto_allow"] + summary["needs_approval"]
            + summary["denied_by_default"] + summary["blocked_by_config"]
            + summary["unsupported"],
            summary["tool_count"])
        catalogue = {tool["name"]: tool for tool in data["tools"]}
        self.assertEqual(catalogue["shell.exec"]["default_outcome"],
                         "blocked")
        self.assertTrue(catalogue["shell.exec"]["blocked_by_config"])

        # Defaults still agree with what the policy engine actually decides.
        # shell.exec is the exception by design: the executor's allow_shell
        # gate rejects it before policy, so the view reports the stricter
        # "blocked" outcome while the policy default is "deny".
        workspace = Path(self.card["workspace"])
        scopes = {
            "fs.read": {"project_id": self.pid,
                        "path": str(workspace / "README.md")},
            "fs.write": {"project_id": self.pid,
                         "path": str(workspace / "x.txt"), "bytes": 1},
            "net.fetch": {"project_id": self.pid,
                          "url": "https://example.com/"},
        }
        for name, scope in scopes.items():
            decision = self.app.policy.evaluate("agent-coder-1", name, scope)
            self.assertEqual(caps[name]["default_outcome"], decision.outcome,
                             f"{name}: {decision.reason}")
            self.assertEqual(caps[name]["risk"], decision.risk)
        shell_scope = {"project_id": self.pid, "cwd": str(workspace),
                       "command": "python3 -m py_compile x.py"}
        shell_decision = self.app.policy.evaluate(
            "agent-coder-1", "shell.exec", shell_scope)
        self.assertEqual(shell_decision.outcome, "deny")
        self.assertEqual(caps["shell.exec"]["default_outcome"], "blocked")


if __name__ == "__main__":
    unittest.main()
