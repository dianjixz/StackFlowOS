/**
 * ToolCards.tsx — render pi tool calls: a compact `ChatToolCalls` summary plus
 * an audit list for the side panel.  Output is bounded by the backend bridge
 * (`_clip`), so rendering it verbatim cannot blow up the page.
 */

import type { ReactNode } from 'react';
import { ChatToolCalls } from '@astryxdesign/core/Chat';
import { HStack, VStack } from '@astryxdesign/core/Layout';
import { Text } from '@astryxdesign/core/Text';
import { Badge } from '@astryxdesign/core/Badge';
import { t } from '../../i18n';
import { toolArgs, toolOutput, toolTarget, type PiToolCall } from './types';

function statusLabel(state: PiToolCall['state']): string {
  if (state === 'running') return t('pi.tool.running');
  if (state === 'error') return t('pi.tool.error');
  return t('pi.tool.done');
}

function bounded(text: string, max: number): string {
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

/** Labelled argument/output detail shared by tool cards and the audit list. */
function ToolDetail({ tool, maxLines }: { tool: PiToolCall; maxLines: number }): ReactNode {
  const args = toolArgs(tool);
  const output = toolOutput(tool);
  if (!args && !output) return null;
  return (
    <VStack gap={1}>
      {args ? (
        <VStack gap={0.5}>
          <Text type="label" size="xsm" color="secondary">{t('pi.tool.args')}</Text>
          <Text type="code" size="xsm" maxLines={maxLines}>{bounded(args, maxLines > 4 ? 1200 : 400)}</Text>
        </VStack>
      ) : null}
      {output ? (
        <VStack gap={0.5}>
          <Text type="label" size="xsm" color="secondary">{t('pi.tool.output')}</Text>
          <Text type="code" size="xsm" maxLines={maxLines}>{bounded(output, maxLines > 4 ? 1600 : 400)}</Text>
        </VStack>
      ) : null}
    </VStack>
  );
}

export function ToolGroup({ tools }: { tools: PiToolCall[] }): ReactNode {
  if (!tools.length) return null;
  return (
    <ChatToolCalls
      label={t('pi.tool.group', { n: tools.length })}
      defaultIsExpanded={tools.length <= 3}
      calls={tools.map((tool) => ({
        name: tool.name || 'tool',
        target: toolTarget(tool),
        status: tool.state,
        duration: typeof tool.durationMs === 'number' ? `${tool.durationMs}ms` : undefined,
        resultDetail: toolArgs(tool) || toolOutput(tool)
          ? <ToolDetail tool={tool} maxLines={6} />
          : undefined,
      }))}
    />
  );
}

/** Detailed, scrollable view of the last few executions (audit panel). */
export function ToolAuditList({ tools }: { tools: PiToolCall[] }): ReactNode {
  const recent = [...tools].slice(-6).reverse();
  if (!recent.length) {
    return <Text size="sm" color="secondary">{t('pi.aside.audit.none')}</Text>;
  }
  const okCount = tools.filter((tool) => tool.state === 'complete').length;
  const errorCount = tools.filter((tool) => tool.state === 'error').length;
  return (
    <VStack gap={2}>
      <HStack gap={2} align="center" wrap="wrap">
        <Badge label={`${t('pi.aside.audit.ok')} ${okCount}`} variant="success" />
        <Badge
          label={`${t('pi.aside.audit.error')} ${errorCount}`}
          variant={errorCount ? 'error' : 'neutral'}
        />
      </HStack>
      {recent.map((tool) => (
        <VStack key={`${tool.id}-${tool.name}`} gap={1}>
          <HStack justify="between" align="center" gap={2}>
            <Text type="code" size="xsm" maxLines={1}>{tool.name || 'tool'}</Text>
            <Badge
              label={statusLabel(tool.state)}
              variant={tool.state === 'error' ? 'error' : tool.state === 'running' ? 'warning' : 'success'}
            />
          </HStack>
          <ToolDetail tool={tool} maxLines={4} />
        </VStack>
      ))}
    </VStack>
  );
}
