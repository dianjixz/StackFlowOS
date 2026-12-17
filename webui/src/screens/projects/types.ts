/**
 * types.ts — the wire shapes the Projects screen reads.
 *
 * The shared store already types the project card; this module adds the
 * fields only the detail screen needs (external workspace mode, milestones,
 * project-scoped leases) plus the task / git / health payloads that are
 * fetched on demand.
 */

import type { Agent, Lease, Project, ProjectCounts } from '../../state/store';

export interface ProjectCard extends Project {
  external?: boolean;
  workspace_mode?: string;
  milestones?: number | unknown[];
  counts?: ProjectCounts;
  agents?: Agent[];
  leases?: Lease[];
  pending_approvals?: number;
}

export interface TaskCheck {
  id: string;
  text?: string;
  done?: boolean;
  note?: string;
}

export interface TaskNote {
  ts?: number;
  author?: string;
  text?: string;
}

export interface TaskArtifact {
  type?: string;
  path?: string;
  title?: string;
  ts?: number;
}

export interface Task {
  id: string;
  project_id?: string;
  title?: string;
  description?: string;
  status: string;
  priority?: number;
  role?: string | null;
  assignee?: string | null;
  created_by?: string | null;
  deps?: string[] | string;
  depends_on?: string[] | string;
  blocked_by?: string[] | string;
  checks?: TaskCheck[];
  notes?: TaskNote[];
  artifacts?: TaskArtifact[];
  created_at?: number;
  updated_at?: number;
  started_at?: number;
  finished_at?: number;
  error?: string | null;
}

export interface GitCommit {
  commit?: string;
  sha?: string;
  hash?: string;
  id?: string;
  subject?: string;
  message?: string;
  title?: string;
  ts?: number | string;
  time?: number | string;
  date?: string;
}

export interface GitChange {
  status?: string;
  path?: string;
  line?: string;
  additions?: number;
  deletions?: number;
}

export interface GitState {
  enabled: boolean;
  repo: boolean;
  reason: string;
  branch: string;
  head: string;
  dirty: boolean;
  commits: GitCommit[];
  changes: GitChange[];
  stat: string;
  /** `diff` plus the changed-file lines, already joined for display. */
  diff: string;
  workspace: string;
  rollback: boolean;
}

export interface HealthCheck {
  id?: string;
  label?: string;
  status?: string;
  message?: string;
  fix?: string;
  checked?: boolean;
}

export interface HealthSummary {
  ok?: number;
  warn?: number;
  fail?: number;
  unchecked?: number;
}

export interface HealthReport {
  ready?: boolean;
  status?: string;
  summary?: HealthSummary;
  checks?: HealthCheck[];
  not_ready_reasons?: string[];
  next_actions?: string[];
}

/* ---- agent permissions (`GET /api/permissions?project_id=...`) ------ */

export interface PermissionCapabilityEntry {
  name: string;
  risk: string;
  description: string;
  default_outcome: string;
  auto_allow: boolean;
  needs_approval: boolean;
  denied_by_default: boolean;
  blocked_by_config: boolean;
  blocked_in_read_only: boolean;
  tools: string[];
  allow_rules: number;
  deny_rules: number;
}

export interface PermissionRuleRow {
  id: string;
  effect: string;
  capability: string;
  principal: string;
  scope: Record<string, unknown>;
  risk_max: string;
  note: string;
  source: string;
  created_by: string;
  created_at: number;
  expires_at?: number | null;
  uses_left?: number | null;
  active: boolean;
  applies_to_project: boolean;
  applies_to_agent: boolean;
  relevant: boolean;
}

export interface ProjectPermissions {
  schema: string;
  defaults: { low: string; medium: string; high: string };
  security: {
    auto_allow_low?: boolean;
    allow_shell?: boolean;
    sandbox?: string;
    medium_default?: string;
    high_default?: string;
  };
  capabilities: PermissionCapabilityEntry[];
  unregistered_capabilities: Array<{ capability: string; tools: string[]; roles: string[] }>;
  rules: PermissionRuleRow[];
  project: {
    id: string;
    workspace_mode: string;
    external: boolean;
    writable: boolean;
    read_only: boolean;
    read_only_reason: string | null;
    workspace_exists: boolean;
    workspace_writable: boolean;
    blocked_tools: string[];
    rules: PermissionRuleRow[];
    allow_rules: PermissionRuleRow[];
    deny_rules: PermissionRuleRow[];
    rule_counts: { allow: number; deny: number; total: number };
    pending_count: number;
  } | null;
  pending_count: number;
}
