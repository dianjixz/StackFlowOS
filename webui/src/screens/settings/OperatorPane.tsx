/**
 * OperatorPane — the assistant's execution envelope (``operator.*``).
 *
 * The chat assistant is the operator's proxy, and the operator complained that
 * a turn always ended with "用满了 6 步工具调用" while nothing in the console
 * could change it.  Everything the loop obeys is editable here, hot-reloaded
 * through ``PATCH /api/config`` (no restart): step budget, shell timeout and
 * the shell allowlist.  Read-only rows show the switches that still apply on
 * top of them (``security.allow_shell`` / ``security.sandbox``).
 */

import { useCallback, useEffect, useState, type ReactNode } from 'react';
import { Badge } from '@astryxdesign/core/Badge';
import { Button } from '@astryxdesign/core/Button';
import { Grid } from '@astryxdesign/core/Grid';
import { VStack } from '@astryxdesign/core/Layout';
import { MetadataList, MetadataListItem } from '@astryxdesign/core/MetadataList';
import { NumberInput } from '@astryxdesign/core/NumberInput';
import { Text } from '@astryxdesign/core/Text';
import { TextInput } from '@astryxdesign/core/TextInput';
import { useT } from '../../i18n';
import { useCanWrite } from '../../session';
import { useStore } from '../../state/store';
import { toast, toastError } from '../../ui/toast';
import {
  PaneSection,
  ViewerNote,
  errorMessage,
  selConfig,
  submitConfigPatch,
} from './common';

type Dict = Record<string, any>;

function asDict(value: unknown): Dict {
  return value && typeof value === 'object' && !Array.isArray(value) ? value as Dict : {};
}

export function OperatorPane(): ReactNode {
  const tr = useT();
  const config = useStore(selConfig);
  const canWrite = useCanWrite();
  const operatorCfg = asDict(config?.operator);
  const securityCfg = asDict(config?.security);

  const [maxSteps, setMaxSteps] = useState<number | null>(null);
  const [repeatLimit, setRepeatLimit] = useState<number | null>(null);
  const [shellTimeout, setShellTimeout] = useState<number | null>(null);
  const [shellCommands, setShellCommands] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    setMaxSteps(
      operatorCfg.max_tool_steps === undefined || operatorCfg.max_tool_steps === null
        ? null : Number(operatorCfg.max_tool_steps));
    setRepeatLimit(
      operatorCfg.repeat_call_limit === undefined || operatorCfg.repeat_call_limit === null
        ? null : Number(operatorCfg.repeat_call_limit));
    setShellTimeout(
      operatorCfg.shell_timeout_s === undefined || operatorCfg.shell_timeout_s === null
        ? null : Number(operatorCfg.shell_timeout_s));
    const commands = operatorCfg.shell_commands;
    setShellCommands(Array.isArray(commands) ? commands.join(', ') : '');
  }, [config]);

  const save = useCallback(async (): Promise<void> => {
    const patch: Dict = {};
    if (maxSteps === null || !Number.isFinite(maxSteps)) {
      setError(tr('settings.operator.invalid.steps'));
      return;
    }
    if (Number(maxSteps) !== Number(operatorCfg.max_tool_steps ?? NaN)) {
      patch.max_tool_steps = Math.round(Number(maxSteps));
    }
    if (repeatLimit === null || !Number.isFinite(repeatLimit)) {
      setError(tr('settings.operator.invalid.repeat'));
      return;
    }
    if (Number(repeatLimit) !== Number(operatorCfg.repeat_call_limit ?? NaN)) {
      patch.repeat_call_limit = Math.round(Number(repeatLimit));
    }
    if (shellTimeout !== null && Number(shellTimeout) !== Number(operatorCfg.shell_timeout_s ?? NaN)) {
      patch.shell_timeout_s = Number(shellTimeout);
    }
    const commands = shellCommands.split(',').map((item) => item.trim()).filter(Boolean);
    if (!commands.length) {
      setError(tr('settings.operator.invalid.commands'));
      return;
    }
    if (JSON.stringify(commands) !== JSON.stringify(operatorCfg.shell_commands ?? [])) {
      patch.shell_commands = commands;
    }
    if (!Object.keys(patch).length) {
      toast(tr('settings.operator.unchanged'), 'info');
      return;
    }
    setSaving(true);
    setError('');
    try {
      const result = await submitConfigPatch({ operator: patch });
      toast(tr('settings.operator.saved'), 'info');
      if (result.restartRequired.length) {
        toast(tr('settings.saved_restart', { fields: result.restartRequired.join(', ') }), 'info');
      }
    } catch (err) {
      setError(errorMessage(err));
      toastError(err);
    } finally {
      setSaving(false);
    }
  }, [maxSteps, repeatLimit, shellTimeout, shellCommands, operatorCfg, tr]);

  return (
    <VStack gap={4}>
      <PaneSection
        title={tr('settings.operator.loop.title')}
        hint={tr('settings.operator.loop.hint')}
        actions={canWrite ? (
          <Button
            label={tr('common.save')}
            size="sm"
            variant="primary"
            isLoading={saving}
            onClick={() => { void save(); }}
          />
        ) : undefined}
      >
        {!canWrite ? <ViewerNote /> : null}
        <VStack gap={3}>
          {error ? <Text size="sm" color="secondary">{error}</Text> : null}
          <Grid columns={{ minWidth: 240, max: 2 }} gap={3}>
            <NumberInput
              label={tr('settings.operator.max_steps')}
              value={maxSteps}
              onChange={setMaxSteps}
              step={1}
              isIntegerOnly
              min={0}
              max={64}
              isDisabled={!canWrite}
              isReadOnly={!canWrite}
              description={tr('settings.operator.max_steps.hint')}
            />
            <NumberInput
              label={tr('settings.operator.repeat_limit')}
              value={repeatLimit}
              onChange={setRepeatLimit}
              step={1}
              isIntegerOnly
              min={0}
              max={10}
              isDisabled={!canWrite}
              isReadOnly={!canWrite}
              description={tr('settings.operator.repeat_limit.hint')}
            />
            <NumberInput
              label={tr('settings.operator.shell_timeout')}
              value={shellTimeout}
              onChange={setShellTimeout}
              step={5}
              min={1}
              isDisabled={!canWrite}
              isReadOnly={!canWrite}
              description={tr('settings.operator.shell_timeout.hint')}
            />
          </Grid>
        </VStack>
      </PaneSection>

      <PaneSection
        title={tr('settings.operator.shell.title')}
        hint={tr('settings.operator.shell.hint')}
        actions={canWrite ? (
          <Button
            label={tr('common.save')}
            size="sm"
            variant="secondary"
            isLoading={saving}
            onClick={() => { void save(); }}
          />
        ) : undefined}
      >
        <VStack gap={3}>
          <TextInput
            label={tr('settings.operator.shell_commands')}
            value={shellCommands}
            onChange={setShellCommands}
            isDisabled={!canWrite}
            isReadOnly={!canWrite}
            description={tr('settings.operator.shell_commands.hint')}
            placeholder="git, python3, pytest, ls, cat"
          />
          <MetadataList columns={2} label={{ position: 'top' }}>
            <MetadataListItem label={tr('settings.operator.allow_shell')}>
              <Badge
                label={securityCfg.allow_shell === false
                  ? tr('settings.operator.off') : tr('settings.operator.on')}
                variant={securityCfg.allow_shell === false ? 'warning' : 'success'}
              />
            </MetadataListItem>
            <MetadataListItem label={tr('settings.operator.sandbox')}>
              <Badge label={String(securityCfg.sandbox ?? 'off')} variant="neutral" />
            </MetadataListItem>
          </MetadataList>
        </VStack>
      </PaneSection>
    </VStack>
  );
}
