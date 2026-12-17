/**
 * SpawnDialog.tsx — "派工": pick a role, a project and (optionally) one task,
 * then `POST /api/agents`.  Viewer roles never reach this dialog.
 */

import { useEffect, useState, type ReactNode } from 'react';
import { Badge } from '@astryxdesign/core/Badge';
import { Banner } from '@astryxdesign/core/Banner';
import { Card } from '@astryxdesign/core/Card';
import { Dialog, DialogHeader } from '@astryxdesign/core/Dialog';
import { Selector } from '@astryxdesign/core/Selector';
import { Button } from '@astryxdesign/core/Button';
import { HStack, VStack } from '@astryxdesign/core/Layout';
import { Text } from '@astryxdesign/core/Text';
import { api } from '../../api/client';
import { t } from '../../i18n';
import { loadState, type Project } from '../../state/store';
import { roleLabel, statusLabel } from '../../ui/format';
import { toast, toastError } from '../../ui/toast';
import { ROLE_ORDER } from './common';
import {
  actionLabel,
  actionRows,
  normalizePermissions,
  outcomeLabel,
  outcomeVariant,
  projectRuleCounts,
  type PermissionsView,
} from './permissions';
import { normalizeTasks, type AgentTask } from './types';

/** Actions the worker executor refuses in a read-only workspace. */
const READ_ONLY_ACTIONS = new Set(['write', 'shell', 'delete']);

export interface SpawnDialogProps {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  projects: Project[];
}

export function SpawnDialog({ isOpen, onOpenChange, projects }: SpawnDialogProps): ReactNode {
  const [role, setRole] = useState<string | null>(null);
  const [projectId, setProjectId] = useState<string | null>(null);
  const [taskId, setTaskId] = useState<string | null>(null);
  const [tasks, setTasks] = useState<AgentTask[]>([]);
  const [tasksLoading, setTasksLoading] = useState(false);
  const [permissions, setPermissions] = useState<PermissionsView | null>(null);
  const [permissionsLoading, setPermissionsLoading] = useState(false);
  const [permissionsError, setPermissionsError] = useState('');
  const [errors, setErrors] = useState<{ role?: string; project?: string }>({});
  const [busy, setBusy] = useState(false);

  /* Reset the form each time the dialog opens. */
  useEffect(() => {
    if (!isOpen) return;
    setRole(null);
    setProjectId(null);
    setTaskId(null);
    setTasks([]);
    setPermissions(null);
    setPermissionsError('');
    setErrors({});
    setBusy(false);
  }, [isOpen]);

  /* Role/permission summary follows the selected project (read-only vs writable).
   * Failures degrade quietly: dispatch itself must not depend on this panel. */
  useEffect(() => {
    if (!isOpen) return undefined;
    let alive = true;
    setPermissionsLoading(true);
    api.getPermissions({ projectId: projectId || '' })
      .then((data) => {
        if (!alive) return;
        setPermissions(normalizePermissions(data));
        setPermissionsError('');
      })
      .catch((error) => {
        if (!alive) return;
        console.warn('[agents] could not load permission summary for spawn dialog', error);
        setPermissionsError(error instanceof Error ? error.message : String(error));
      })
      .finally(() => {
        if (alive) setPermissionsLoading(false);
      });
    return () => { alive = false; };
  }, [isOpen, projectId]);

  /* The task list follows the selected project. */
  useEffect(() => {
    if (!isOpen || !projectId) {
      setTasks([]);
      return undefined;
    }
    let alive = true;
    setTasksLoading(true);
    api.getTasks(projectId)
      .then((data) => {
        if (alive) setTasks(normalizeTasks(data));
      })
      .catch((error) => {
        console.warn('[agents] could not load tasks for spawn dialog', error);
        if (alive) setTasks([]);
      })
      .finally(() => {
        if (alive) setTasksLoading(false);
      });
    return () => { alive = false; };
  }, [isOpen, projectId]);

  const submit = async (): Promise<void> => {
    const nextErrors: { role?: string; project?: string } = {};
    if (!role) nextErrors.role = t('agents.spawn.role_required');
    if (!projectId) nextErrors.project = t('agents.spawn.project_required');
    setErrors(nextErrors);
    if (Object.keys(nextErrors).length || !role || !projectId) return;
    setBusy(true);
    try {
      const result = await api.spawnAgent(role, projectId, taskId) as { id?: string; display_name?: string } | null;
      const name = result?.display_name || roleLabel(role);
      toast(t('agents.spawn.success', { name }), 'info');
      await loadState({ quiet: true }).catch(() => null);
      onOpenChange(false);
    } catch (error) {
      toastError(error);
    } finally {
      setBusy(false);
    }
  };

  const roleInfo = role && permissions
    ? permissions.roles.find((item) => item.name === role) || null
    : null;
  const projectInfo = projectId && permissions && permissions.project
    && permissions.project.id === projectId
    ? permissions.project
    : null;
  // Project rule coverage; quiet when the permission request failed or the
  // project payload has no rule summary.
  const ruleCounts = projectInfo ? projectRuleCounts(permissions) : null;
  const actionRowsForRole = roleInfo
    ? actionRows(roleInfo.summary.actions).map((row) => ({
      ...row,
      refused: Boolean(projectInfo?.read_only) && READ_ONLY_ACTIONS.has(row.action),
    }))
    : [];

  return (
    <Dialog
      isOpen={isOpen}
      onOpenChange={onOpenChange}
      purpose="form"
      width={480}
      padding={5}
    >
      <VStack gap={4}>
        <DialogHeader
          title={t('agents.spawn.title')}
          subtitle={t('agents.spawn.subtitle')}
          onOpenChange={onOpenChange}
        />
        <VStack gap={3}>
          <Selector
            label={t('agents.spawn.role_label')}
            placeholder={t('agents.spawn.role')}
            options={ROLE_ORDER.map((value) => ({ value, label: roleLabel(value) }))}
            value={role}
            onChange={(value) => {
              setRole(value);
              setErrors((prev) => ({ ...prev, role: undefined }));
            }}
            hasClear
            status={errors.role ? { type: 'error', message: errors.role } : undefined}
          />
          <Selector
            label={t('agents.spawn.project_label')}
            placeholder={t('agents.spawn.project')}
            options={projects.map((project) => ({ value: project.id, label: project.name || project.id }))}
            value={projectId}
            onChange={(value) => {
              setProjectId(value);
              setTaskId(null);
              setErrors((prev) => ({ ...prev, project: undefined }));
            }}
            hasClear
            status={errors.project ? { type: 'error', message: errors.project } : undefined}
          />
          <Selector
            label={t('agents.spawn.task')}
            placeholder={t('agents.spawn.task_none')}
            options={tasks.map((task) => ({
              value: task.id,
              label: task.title || task.id,
              description: statusLabel(task.status),
            }))}
            value={taskId}
            onChange={setTaskId}
            hasClear
            isDisabled={!projectId || tasksLoading}
            description={tasksLoading ? t('agents.spawn.tasks_loading') : undefined}
          />
          {role ? (
            <Card padding={3}>
              <VStack gap={2}>
                <HStack justify="between" align="center" gap={2}>
                  <Text type="label" weight="semibold">{t('agents.spawn.perms.title')}</Text>
                  {roleInfo ? (
                    <Badge
                      variant="neutral"
                      label={t('agents.perms.tools_count', { n: roleInfo.summary.tool_count })}
                    />
                  ) : null}
                </HStack>
                {permissionsLoading && !roleInfo ? (
                  <Text size="sm" color="secondary">{t('agents.spawn.perms.loading')}</Text>
                ) : null}
                {!permissionsLoading && !roleInfo ? (
                  <Text size="sm" color="secondary">{t('agents.spawn.perms.unavailable')}</Text>
                ) : null}
                {roleInfo ? (
                  <>
                    <Text size="sm" color="secondary">
                      {t('agents.perms.role_summary', {
                        auto: roleInfo.summary.auto_allow,
                        approval: roleInfo.summary.needs_approval,
                      })}
                    </Text>
                    {actionRowsForRole.length ? (
                      <VStack gap={1}>
                        {actionRowsForRole.map((row) => (
                          <HStack key={row.action} justify="between" align="center" gap={2}>
                            <Text size="sm">{actionLabel(row.action)}</Text>
                            <Badge
                              variant={row.refused ? 'error' : outcomeVariant(row.outcome)}
                              label={row.refused
                                ? t('agents.spawn.perms.readonly.refused')
                                : outcomeLabel(row.outcome)}
                            />
                          </HStack>
                        ))}
                      </VStack>
                    ) : null}
                    {roleInfo.summary.unsupported > 0 ? (
                      <Text size="xsm" color="secondary">
                        {t('agents.perms.unsupported')}
                      </Text>
                    ) : null}
                    {!projectId ? (
                      <Text size="xsm" color="secondary">{t('agents.spawn.perms.project_hint')}</Text>
                    ) : null}
                    {projectId && permissionsLoading && !projectInfo ? (
                      <Text size="xsm" color="secondary">{t('agents.spawn.perms.project_loading')}</Text>
                    ) : null}
                    {projectId && !permissionsLoading && !projectInfo ? (
                      <Text size="xsm" color="secondary">{t('agents.spawn.perms.unavailable')}</Text>
                    ) : null}
                    {projectInfo && projectInfo.read_only ? (
                      <Banner
                        status="warning"
                        container="section"
                        title={t('agents.spawn.perms.readonly.title')}
                        description={t('agents.spawn.perms.readonly.text')}
                      />
                    ) : null}
                    {projectInfo && !projectInfo.read_only ? (
                      <Text size="xsm" color="secondary">{t('agents.spawn.perms.writable')}</Text>
                    ) : null}
                    {ruleCounts ? (
                      <Text size="xsm" color="secondary">
                        {projectInfo?.read_only
                          ? t('agents.spawn.perms.rules_readonly', {
                            allow: ruleCounts.allow,
                            deny: ruleCounts.deny,
                          })
                          : ruleCounts.total > 0
                          ? t('agents.spawn.perms.rules', {
                            allow: ruleCounts.allow,
                            deny: ruleCounts.deny,
                          })
                          : t('agents.spawn.perms.rules_none')}
                      </Text>
                    ) : null}
                  </>
                ) : null}
                {permissionsError && roleInfo ? (
                  <Text size="xsm" color="secondary">{t('agents.spawn.perms.unavailable')}</Text>
                ) : null}
              </VStack>
            </Card>
          ) : null}
        </VStack>
        <HStack justify="end" gap={2}>
          <Button
            label={t('agents.spawn.cancel')}
            variant="ghost"
            onClick={() => onOpenChange(false)}
            isDisabled={busy}
          />
          <Button
            label={t('agents.spawn.submit')}
            variant="primary"
            onClick={() => { void submit(); }}
            isLoading={busy}
          />
        </HStack>
      </VStack>
    </Dialog>
  );
}
