/**
 * permissions.ts — wire shapes and view helpers for `GET /api/permissions`.
 *
 * The backend (`stackflowos/permission_view.py`) owns the permission
 * semantics; this module only normalises its `stackflow.permissions/v1`
 * payload so the Agent screen (chat sidebar + spawn dialog) can render it
 * without guessing.  Every helper degrades to a readable fallback when the
 * endpoint is unavailable, because the chat itself must never depend on it.
 */

import { t } from '../../i18n';

export type PermissionOutcome = 'allow' | 'ask' | 'deny' | 'blocked' | 'invalid' | 'none';

export interface PermissionTool {
  name: string;
  capability: string;
  capability_risk?: string | null;
  risk_hint: string;
  risk: string;
  description: string;
  default_outcome: PermissionOutcome;
  auto_allow: boolean;
  needs_approval: boolean;
  denied_by_default: boolean;
  blocked_by_config: boolean;
  policy_supported: boolean;
  blocked_in_read_only: boolean;
  roles: string[];
  allowed: boolean;
}

export interface PermissionRoleSummary {
  tool_count: number;
  auto_allow: number;
  needs_approval: number;
  denied_by_default: number;
  blocked_by_config: number;
  policy_supported: number;
  unsupported: number;
  risk_counts: Record<string, number>;
  actions: Record<string, string>;
}

export interface PermissionRole {
  name: string;
  display: string;
  description: string;
  color: string;
  ephemeral: boolean;
  can_spawn: boolean;
  default_task_role: boolean;
  tools: PermissionTool[];
  missing_tools: string[];
  summary: PermissionRoleSummary;
}

export interface PermissionApproval {
  id: string;
  principal: string;
  capability: string;
  risk: string;
  scope?: Record<string, unknown>;
  reason?: string;
  project_id?: string | null;
  task_id?: string | null;
  status: string;
  mode?: string | null;
  created_at?: number;
  expires_at?: number;
  age_ms?: number | null;
  expires_in_ms?: number | null;
}

export interface PermissionEvent {
  seq: number;
  ts: number;
  type: string;
  kind: string;
  tool?: string | null;
  capability?: string | null;
  request_id?: string | null;
  principal?: string | null;
  risk?: string | null;
  decision?: string | null;
  by?: string | null;
  status?: string | null;
  reason?: string | null;
  project_id?: string | null;
  age_ms?: number | null;
}

export interface PermissionProjectAgent {
  id: string;
  role: string;
  display_name: string;
  status: string;
  pending_approvals: number;
}

export interface PermissionProject {
  id: string;
  name: string;
  status: string;
  workspace: string;
  workspace_mode: string;
  external: boolean;
  attached: boolean;
  writable: boolean;
  read_only: boolean;
  read_only_reason: string | null;
  workspace_exists: boolean;
  workspace_writable: boolean;
  blocked_tools: string[];
  rule_counts?: { allow?: number; deny?: number; total?: number };
  pending_count?: number;
  agents?: PermissionProjectAgent[];
}

export interface PermissionAgent {
  id: string;
  display_name: string;
  role: string;
  role_display: string;
  role_description: string;
  status: string;
  project_id?: string | null;
  task_id?: string | null;
  principal: string;
  tools: PermissionTool[];
  tool_summary: PermissionRoleSummary;
  writable?: boolean | null;
  read_only?: boolean | null;
  pending_approvals: PermissionApproval[];
  pending_count: number;
  recent_events: PermissionEvent[];
}

/** Minimal rule row needed for project-level coverage summaries. */
export interface PermissionRuleLite {
  id: string;
  effect: string;
  capability: string;
  principal: string;
  scope: Record<string, unknown>;
}

export interface PermissionsView {
  schema: string;
  generated_at: number;
  filters: { project_id: string | null; agent_id: string | null };
  defaults: { low: string; medium: string; high: string };
  roles: PermissionRole[];
  security: Record<string, unknown>;
  capabilities: unknown[];
  unregistered_capabilities: Array<{ capability: string; tools: string[]; roles: string[] }>;
  rules: PermissionRuleLite[];
  pending_approvals: PermissionApproval[];
  pending_count: number;
  project: PermissionProject | null;
  agent: PermissionAgent | null;
}

/* ------------------------------------------------------------------ */
/* normalisers                                                         */
/* ------------------------------------------------------------------ */

const asRecord = (value: unknown): Record<string, unknown> | null =>
  value && typeof value === 'object' && !Array.isArray(value)
    ? (value as Record<string, unknown>)
    : null;

const asString = (value: unknown, fallback = ''): string =>
  value === undefined || value === null ? fallback : String(value);

const asNumber = (value: unknown, fallback = 0): number => {
  const num = Number(value);
  return Number.isFinite(num) ? num : fallback;
};

const asBool = (value: unknown, fallback = false): boolean =>
  value === undefined || value === null ? fallback : Boolean(value);

const asStringList = (value: unknown): string[] =>
  Array.isArray(value) ? value.map((item) => String(item)) : [];

const OUTCOMES: ReadonlySet<string> = new Set([
  'allow', 'ask', 'deny', 'blocked', 'invalid', 'none',
]);

function asOutcome(value: unknown): PermissionOutcome {
  const text = asString(value, 'none');
  return (OUTCOMES.has(text) ? text : 'none') as PermissionOutcome;
}

function normalizeTool(value: unknown): PermissionTool | null {
  const row = asRecord(value);
  if (!row) return null;
  const name = asString(row.name);
  if (!name) return null;
  const outcome = asOutcome(row.default_outcome);
  return {
    name,
    capability: asString(row.capability),
    capability_risk: row.capability_risk === undefined || row.capability_risk === null
      ? null : String(row.capability_risk),
    risk_hint: asString(row.risk_hint, 'low'),
    risk: asString(row.risk, 'low'),
    description: asString(row.description),
    default_outcome: outcome,
    auto_allow: asBool(row.auto_allow, outcome === 'allow'),
    needs_approval: asBool(row.needs_approval, outcome === 'ask'),
    denied_by_default: asBool(row.denied_by_default, outcome === 'deny'),
    blocked_by_config: asBool(row.blocked_by_config, outcome === 'blocked'),
    policy_supported: asBool(row.policy_supported, outcome !== 'invalid'),
    blocked_in_read_only: asBool(row.blocked_in_read_only),
    roles: asStringList(row.roles),
    allowed: asBool(row.allowed, true),
  };
}

function asToolList(value: unknown): PermissionTool[] {
  if (!Array.isArray(value)) return [];
  return value.map(normalizeTool).filter((item): item is PermissionTool => item !== null);
}

function asActionMap(value: unknown): Record<string, string> {
  const row = asRecord(value);
  if (!row) return {};
  const out: Record<string, string> = {};
  for (const [key, item] of Object.entries(row)) out[key] = asString(item, 'none');
  return out;
}

function asRiskCounts(value: unknown): Record<string, number> {
  const row = asRecord(value);
  if (!row) return {};
  const out: Record<string, number> = {};
  for (const [key, item] of Object.entries(row)) out[key] = asNumber(item);
  return out;
}

function normalizeSummary(value: unknown, tools: PermissionTool[]): PermissionRoleSummary {
  const row = asRecord(value) || {};
  return {
    tool_count: asNumber(row.tool_count, tools.length),
    auto_allow: asNumber(row.auto_allow, tools.filter((tool) => tool.auto_allow).length),
    needs_approval: asNumber(row.needs_approval, tools.filter((tool) => tool.needs_approval).length),
    denied_by_default: asNumber(
      row.denied_by_default, tools.filter((tool) => tool.denied_by_default).length,
    ),
    blocked_by_config: asNumber(
      row.blocked_by_config, tools.filter((tool) => tool.blocked_by_config).length,
    ),
    policy_supported: asNumber(
      row.policy_supported, tools.filter((tool) => tool.policy_supported).length,
    ),
    unsupported: asNumber(row.unsupported, tools.filter((tool) => !tool.policy_supported).length),
    risk_counts: asRiskCounts(row.risk_counts),
    actions: asActionMap(row.actions),
  };
}

function normalizeRole(value: unknown): PermissionRole | null {
  const row = asRecord(value);
  if (!row) return null;
  const name = asString(row.name);
  if (!name) return null;
  const tools = asToolList(row.tools);
  return {
    name,
    display: asString(row.display, name),
    description: asString(row.description),
    color: asString(row.color),
    ephemeral: asBool(row.ephemeral, true),
    can_spawn: asBool(row.can_spawn),
    default_task_role: asBool(row.default_task_role, true),
    tools,
    missing_tools: asStringList(row.missing_tools),
    summary: normalizeSummary(row.summary, tools),
  };
}

function normalizeApproval(value: unknown): PermissionApproval | null {
  const row = asRecord(value);
  if (!row) return null;
  const id = asString(row.id);
  if (!id) return null;
  const scope = asRecord(row.scope);
  return {
    id,
    principal: asString(row.principal),
    capability: asString(row.capability),
    risk: asString(row.risk),
    ...(scope ? { scope } : {}),
    reason: asString(row.reason),
    project_id: row.project_id === undefined || row.project_id === null ? null : String(row.project_id),
    task_id: row.task_id === undefined || row.task_id === null ? null : String(row.task_id),
    status: asString(row.status, 'pending'),
    mode: row.mode === undefined || row.mode === null ? null : String(row.mode),
    created_at: asNumber(row.created_at),
    expires_at: asNumber(row.expires_at),
    age_ms: row.age_ms === undefined || row.age_ms === null ? null : asNumber(row.age_ms),
    expires_in_ms: row.expires_in_ms === undefined || row.expires_in_ms === null
      ? null : asNumber(row.expires_in_ms),
  };
}

function asApprovalList(value: unknown): PermissionApproval[] {
  if (!Array.isArray(value)) return [];
  return value.map(normalizeApproval).filter((item): item is PermissionApproval => item !== null);
}

function normalizeEvent(value: unknown): PermissionEvent | null {
  const row = asRecord(value);
  if (!row) return null;
  const type = asString(row.type);
  if (!type) return null;
  return {
    seq: asNumber(row.seq),
    ts: asNumber(row.ts),
    type,
    kind: asString(row.kind, 'other'),
    tool: row.tool === undefined || row.tool === null ? null : String(row.tool),
    capability: row.capability === undefined || row.capability === null ? null : String(row.capability),
    request_id: row.request_id === undefined || row.request_id === null ? null : String(row.request_id),
    principal: row.principal === undefined || row.principal === null ? null : String(row.principal),
    risk: row.risk === undefined || row.risk === null ? null : String(row.risk),
    decision: row.decision === undefined || row.decision === null ? null : String(row.decision),
    by: row.by === undefined || row.by === null ? null : String(row.by),
    status: row.status === undefined || row.status === null ? null : String(row.status),
    reason: row.reason === undefined || row.reason === null ? null : String(row.reason),
    project_id: row.project_id === undefined || row.project_id === null ? null : String(row.project_id),
    age_ms: row.age_ms === undefined || row.age_ms === null ? null : asNumber(row.age_ms),
  };
}

function normalizeRuleLite(value: unknown): PermissionRuleLite | null {
  const row = asRecord(value);
  if (!row) return null;
  const id = asString(row.id);
  if (!id) return null;
  return {
    id,
    effect: asString(row.effect, 'allow'),
    capability: asString(row.capability),
    principal: asString(row.principal, '*'),
    scope: asRecord(row.scope) || {},
  };
}

function normalizeProject(value: unknown): PermissionProject | null {
  const row = asRecord(value);
  if (!row) return null;
  const id = asString(row.id);
  if (!id) return null;
  const counts = asRecord(row.rule_counts);
  const agents = Array.isArray(row.agents)
    ? row.agents.flatMap((item): PermissionProjectAgent[] => {
      const agent = asRecord(item);
      if (!agent) return [];
      const agentId = asString(agent.id);
      if (!agentId) return [];
      return [{
        id: agentId,
        role: asString(agent.role),
        display_name: asString(agent.display_name, agentId),
        status: asString(agent.status),
        pending_approvals: asNumber(agent.pending_approvals),
      }];
    })
    : [];
  return {
    id,
    name: asString(row.name, id),
    status: asString(row.status),
    workspace: asString(row.workspace),
    workspace_mode: asString(row.workspace_mode, 'managed'),
    external: asBool(row.external),
    attached: asBool(row.attached, asBool(row.external)),
    writable: asBool(row.writable),
    read_only: asBool(row.read_only, !asBool(row.writable)),
    read_only_reason: row.read_only_reason === undefined || row.read_only_reason === null
      ? null : String(row.read_only_reason),
    workspace_exists: asBool(row.workspace_exists),
    workspace_writable: asBool(row.workspace_writable),
    blocked_tools: asStringList(row.blocked_tools),
    ...(counts ? {
      rule_counts: (() => {
        const allow = asNumber(counts.allow);
        const deny = asNumber(counts.deny);
        return {
          allow,
          deny,
          total: counts.total === undefined || counts.total === null
            ? allow + deny
            : asNumber(counts.total),
        };
      })(),
    } : {}),
    pending_count: asNumber(row.pending_count),
    agents,
  };
}

function normalizeAgent(value: unknown): PermissionAgent | null {
  const row = asRecord(value);
  if (!row) return null;
  const id = asString(row.id);
  if (!id) return null;
  const tools = asToolList(row.tools);
  return {
    id,
    display_name: asString(row.display_name, id),
    role: asString(row.role),
    role_display: asString(row.role_display, asString(row.role)),
    role_description: asString(row.role_description),
    status: asString(row.status),
    project_id: row.project_id === undefined || row.project_id === null ? null : String(row.project_id),
    task_id: row.task_id === undefined || row.task_id === null ? null : String(row.task_id),
    principal: asString(row.principal, id),
    tools,
    tool_summary: normalizeSummary(row.tool_summary, tools),
    writable: row.writable === undefined || row.writable === null ? null : Boolean(row.writable),
    read_only: row.read_only === undefined || row.read_only === null ? null : Boolean(row.read_only),
    pending_approvals: asApprovalList(row.pending_approvals),
    pending_count: asNumber(row.pending_count),
    recent_events: Array.isArray(row.recent_events)
      ? row.recent_events.map(normalizeEvent).filter((item): item is PermissionEvent => item !== null)
      : [],
  };
}

/** Normalise `GET /api/permissions`; `null` means "unusable, degrade calmly". */
export function normalizePermissions(value: unknown): PermissionsView | null {
  const row = asRecord(value);
  if (!row || !Array.isArray(row.roles)) return null;
  const filters = asRecord(row.filters) || {};
  const defaults = asRecord(row.defaults) || {};
  const security = asRecord(row.security) || {};
  return {
    schema: asString(row.schema),
    generated_at: asNumber(row.generated_at),
    filters: {
      project_id: filters.project_id === undefined || filters.project_id === null
        ? null : String(filters.project_id),
      agent_id: filters.agent_id === undefined || filters.agent_id === null
        ? null : String(filters.agent_id),
    },
    defaults: {
      low: asString(defaults.low, 'ask'),
      medium: asString(defaults.medium, 'ask'),
      high: asString(defaults.high, 'ask'),
    },
    roles: row.roles.map(normalizeRole).filter((item): item is PermissionRole => item !== null),
    security,
    capabilities: Array.isArray(row.capabilities) ? row.capabilities : [],
    unregistered_capabilities: Array.isArray(row.unregistered_capabilities)
      ? row.unregistered_capabilities.flatMap((item): Array<{ capability: string; tools: string[]; roles: string[] }> => {
        const entry = asRecord(item);
        if (!entry) return [];
        const capability = asString(entry.capability);
        if (!capability) return [];
        return [{
          capability,
          tools: asStringList(entry.tools),
          roles: asStringList(entry.roles),
        }];
      })
      : [],
    rules: Array.isArray(row.rules)
      ? row.rules.map(normalizeRuleLite).filter((item): item is PermissionRuleLite => item !== null)
      : [],
    pending_approvals: asApprovalList(row.pending_approvals),
    pending_count: asNumber(row.pending_count),
    project: normalizeProject(row.project),
    agent: normalizeAgent(row.agent),
  };
}

/* ------------------------------------------------------------------ */
/* view helpers                                                        */
/* ------------------------------------------------------------------ */

/** Preferred display order for the role action rows. */
export const ACTION_ORDER: readonly string[] = [
  'write', 'shell', 'net', 'delete', 'spawn', 'kill',
  'project_update', 'memory_write', 'capability', 'read',
];

const ACTION_KEYS: Record<string, string> = {
  read: 'agents.perms.action.read',
  write: 'agents.perms.action.write',
  delete: 'agents.perms.action.delete',
  shell: 'agents.perms.action.shell',
  net: 'agents.perms.action.net',
  spawn: 'agents.perms.action.spawn',
  kill: 'agents.perms.action.kill',
  project_update: 'agents.perms.action.project_update',
  memory_write: 'agents.perms.action.memory_write',
  capability: 'agents.perms.action.capability',
};

const OUTCOME_KEYS: Record<string, string> = {
  allow: 'agents.perms.outcome.allow',
  ask: 'agents.perms.outcome.ask',
  deny: 'agents.perms.outcome.deny',
  blocked: 'agents.perms.outcome.blocked',
  invalid: 'agents.perms.outcome.invalid',
  none: 'agents.perms.outcome.none',
};

export function actionLabel(action: string): string {
  const key = ACTION_KEYS[action];
  return key ? t(key, {}, action) : action;
}

export function outcomeLabel(outcome: string): string {
  return t(OUTCOME_KEYS[outcome] || OUTCOME_KEYS.none);
}

export function outcomeVariant(outcome: string): 'success' | 'warning' | 'error' | 'neutral' {
  switch (outcome) {
    case 'allow':
      return 'success';
    case 'ask':
      return 'warning';
    case 'deny':
    case 'blocked':
    case 'invalid':
      return 'error';
    default:
      return 'neutral';
  }
}

export interface ActionRow {
  action: string;
  outcome: string;
}

/** Actions the role can actually attempt, ordered for a compact summary. */
export function actionRows(actions: Record<string, string>): ActionRow[] {
  const rows: ActionRow[] = [];
  const seen = new Set<string>();
  for (const action of ACTION_ORDER) {
    if (seen.has(action)) continue;
    seen.add(action);
    const outcome = actions[action];
    if (outcome && outcome !== 'none') rows.push({ action, outcome });
  }
  for (const [action, outcome] of Object.entries(actions || {})) {
    if (seen.has(action) || outcome === 'none') continue;
    rows.push({ action, outcome });
  }
  return rows;
}

export function workspaceModeLabel(
  project: Pick<PermissionProject, 'workspace_mode' | 'external' | 'writable'> | null | undefined,
): string {
  if (!project) return t('agents.perms.project.none');
  const mode = project.workspace_mode || (project.external ? 'attached-ro' : 'managed');
  if (mode === 'attached-ro') return t('agents.perms.project.attached_ro');
  if (mode === 'attached-rw') return t('agents.perms.project.attached_rw');
  return t('agents.perms.project.managed');
}

export interface ProjectRuleCounts {
  total: number;
  allow: number;
  deny: number;
}

/**
 * Project-level active rule counts for the sidebar card / spawn dialog.
 *
 * Prefers `project.rule_counts` (all project-relevant rules, including rules
 * for other principals); falls back to `rules[]` (query-scoped) when the
 * backend omitted the summary.  `null` means "no project context" — callers
 * stay quiet instead of claiming zero rules.
 */
export function projectRuleCounts(view: PermissionsView | null): ProjectRuleCounts | null {
  if (!view || !view.project) return null;
  const counts = view.project.rule_counts;
  if (counts && (counts.total !== undefined || counts.allow !== undefined || counts.deny !== undefined)) {
    const allow = Number(counts.allow) || 0;
    const deny = Number(counts.deny) || 0;
    const total = counts.total === undefined || counts.total === null
      ? allow + deny
      : Number(counts.total) || 0;
    return { total, allow, deny };
  }
  const rules = Array.isArray(view.rules) ? view.rules : [];
  const allow = rules.filter((rule) => rule.effect === 'allow').length;
  const deny = rules.filter((rule) => rule.effect === 'deny').length;
  return { total: rules.length, allow, deny };
}

/** Split a role's tools for the sidebar badges, preserving backend order. */
export function splitRoleTools(tools: PermissionTool[]): {
  auto: PermissionTool[];
  approval: PermissionTool[];
  blocked: PermissionTool[];
  unsupported: PermissionTool[];
} {
  return {
    auto: tools.filter((tool) => tool.auto_allow),
    approval: tools.filter((tool) => tool.needs_approval || tool.denied_by_default),
    blocked: tools.filter((tool) => tool.blocked_by_config),
    unsupported: tools.filter((tool) => !tool.policy_supported),
  };
}
