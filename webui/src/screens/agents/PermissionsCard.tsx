/**
 * PermissionsCard.tsx — the "权限" card in the Agent conversation sidebar.
 *
 * Answers, at a glance: which tools this agent's role can use (auto-allowed vs
 * still needing human approval), whether the project workspace is writable or
 * read-only, how many approvals are waiting on this agent, and where to go to
 * act on them.  Data comes from `GET /api/permissions?agent_id=...`; when that
 * request fails the card falls back to the live pending count and a calm note.
 */

import type { ReactNode } from 'react';
import { Badge } from '@astryxdesign/core/Badge';
import { Button } from '@astryxdesign/core/Button';
import { Card } from '@astryxdesign/core/Card';
import { Divider } from '@astryxdesign/core/Divider';
import { HStack, VStack } from '@astryxdesign/core/Layout';
import { Text } from '@astryxdesign/core/Text';
import { Cog6ToothIcon, ShieldCheckIcon } from '@heroicons/react/24/outline';
import { t } from '../../i18n';
import {
  projectRuleCounts,
  splitRoleTools,
  workspaceModeLabel,
  type PermissionsView,
} from './permissions';

export interface PermissionsCardProps {
  permissions: PermissionsView | null;
  loading: boolean;
  error: string;
  /** Live pending count for this agent (from the store/SSE, not the fetch). */
  pending: number;
  /** Project bound to the agent, when known (used for the empty fallback). */
  projectId?: string;
  onNavigateApprovals: () => void;
  onNavigateSettings: () => void;
}

function ToolBadges({
  tools,
  variant,
}: {
  tools: { name: string }[];
  variant: 'success' | 'warning' | 'error';
}): ReactNode {
  if (!tools.length) {
    return <Text size="sm" color="secondary">{t('agents.perms.none')}</Text>;
  }
  return (
    <HStack gap={1} wrap="wrap">
      {tools.map((tool) => (
        <Badge key={tool.name} label={tool.name} variant={variant} />
      ))}
    </HStack>
  );
}

export function PermissionsCard({
  permissions,
  loading,
  error,
  pending,
  projectId,
  onNavigateApprovals,
  onNavigateSettings,
}: PermissionsCardProps): ReactNode {
  const agent = permissions?.agent || null;
  const project = permissions?.project || null;
  const roleTools = agent?.tools || [];
  // In a read-only workspace the executor refuses writes/shell before policy,
  // so those tools are shown as refused instead of "needs approval".
  const blockedInProject = new Set(
    project?.read_only ? (project.blocked_tools || []) : [],
  );
  const activeTools = roleTools.filter(
    (tool) => !blockedInProject.has(tool.name) && !tool.blocked_by_config
      && tool.policy_supported,
  );
  const { auto, approval } = splitRoleTools(activeTools);
  const readOnlyBlocked = roleTools.filter((tool) => blockedInProject.has(tool.name));
  const configBlocked = roleTools.filter(
    (tool) => tool.blocked_by_config && !blockedInProject.has(tool.name),
  );
  const unsupported = roleTools.filter((tool) => !tool.policy_supported);
  // Project-level rule coverage: the tool groups above are the default policy;
  // active project rules may auto-allow some of the "needs approval" tools
  // (when their principal + scope match).  No project context -> stay quiet.
  const ruleCounts = projectRuleCounts(permissions);

  return (
    <Card padding={3}>
      <VStack gap={2}>
        <HStack justify="between" align="center" gap={2}>
          <Text type="label" weight="semibold">{t('agents.perms.title')}</Text>
          {agent ? (
            <Badge
              variant="neutral"
              label={t('agents.perms.tools_count', { n: roleTools.length })}
            />
          ) : null}
        </HStack>

        {!agent && loading ? (
          <Text size="sm" color="secondary">{t('agents.perms.loading')}</Text>
        ) : null}
        {!agent && !loading ? (
          <Text size="sm" color="secondary">{t('agents.perms.unavailable')}</Text>
        ) : null}

        {agent ? (
          <>
            {/* role tools: what runs automatically vs what waits for a human */}
            <VStack gap={1.5}>
              <Text size="xsm" color="secondary">{t('agents.perms.role_tools')}</Text>
              <Text size="xsm" color="secondary">{t('agents.perms.auto_allow')}</Text>
              <ToolBadges tools={auto} variant="success" />
              <Text size="xsm" color="secondary">{t('agents.perms.needs_approval')}</Text>
              <ToolBadges tools={approval} variant="warning" />
              {readOnlyBlocked.length ? (
                <>
                  <Text size="xsm" color="secondary">{t('agents.perms.readonly_blocked')}</Text>
                  <ToolBadges tools={readOnlyBlocked} variant="error" />
                </>
              ) : null}
              {configBlocked.length ? (
                <>
                  <Text size="xsm" color="secondary">{t('agents.perms.blocked')}</Text>
                  <ToolBadges tools={configBlocked} variant="error" />
                </>
              ) : null}
              {unsupported.length ? (
                <>
                  <Text size="xsm" color="secondary">{t('agents.perms.unsupported')}</Text>
                  <ToolBadges tools={unsupported} variant="error" />
                </>
              ) : null}
              {ruleCounts ? (
                <Text size="xsm" color="secondary">
                  {project?.read_only
                    ? t('agents.perms.rules_readonly_note', {
                      allow: ruleCounts.allow,
                      deny: ruleCounts.deny,
                    })
                    : ruleCounts.total > 0
                    ? t('agents.perms.rules_note', {
                      allow: ruleCounts.allow,
                      deny: ruleCounts.deny,
                    })
                    : t('agents.perms.rules_none')}
                </Text>
              ) : null}
            </VStack>

            <Divider />

            {/* workspace access mode */}
            <VStack gap={1.5}>
              <HStack justify="between" align="center" gap={2}>
                <Text type="label" weight="semibold">{t('agents.perms.project')}</Text>
                {project ? (
                  <Badge
                    variant={project.read_only ? 'warning' : 'success'}
                    label={t(project.read_only
                      ? 'agents.perms.read_only_badge'
                      : 'agents.perms.writable_badge')}
                  />
                ) : null}
              </HStack>
              {project ? (
                <>
                  <Text size="sm" weight="semibold">{workspaceModeLabel(project)}</Text>
                  <Text size="sm" color="secondary">
                    {t(project.read_only
                      ? 'agents.perms.readonly_note'
                      : 'agents.perms.writable_note')}
                  </Text>
                </>
              ) : (
                <Text size="sm" color="secondary">
                  {t(projectId
                    ? 'agents.perms.unavailable'
                    : 'agents.perms.project.none')}
                </Text>
              )}
            </VStack>
          </>
        ) : null}

        <Divider />

        {/* pending approvals for this agent (live count) */}
        <VStack gap={1.5}>
          <HStack justify="between" align="center" gap={2}>
            <Text type="label" weight="semibold">{t('agents.perms.pending')}</Text>
            <Badge
              variant={pending ? 'warning' : 'neutral'}
              label={String(pending)}
            />
          </HStack>
          <Text size="sm" color="secondary">
            {pending
              ? t('agents.perms.pending.count', { n: pending })
              : t('agents.perms.pending.none')}
          </Text>
          {error && !agent ? (
            <Text size="xsm" color="secondary">{t('agents.perms.unavailable')}</Text>
          ) : null}
          <HStack gap={2} wrap="wrap">
            <Button
              label={t('agents.perms.open_approvals')}
              variant="ghost"
              size="sm"
              icon={<ShieldCheckIcon width={16} height={16} />}
              onClick={onNavigateApprovals}
            />
            <Button
              label={t('agents.perms.open_settings')}
              variant="ghost"
              size="sm"
              icon={<Cog6ToothIcon width={16} height={16} />}
              onClick={onNavigateSettings}
            />
          </HStack>
        </VStack>
      </VStack>
    </Card>
  );
}
