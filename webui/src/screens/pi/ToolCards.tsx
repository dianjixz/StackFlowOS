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
import { toolOutput, toolTarget, type PiToolCall } from './types';

function statusLabel(state: PiToolCall['state']): string {
  if (state === 'running') return t('pi.tool.running');
  if (state === 'error') return t('pi.tool.error');
  return t('pi.tool.done');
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
  return (
    <VStack gap={2}>
      {recent.map((tool) => (
        <VStack key={`${tool.id}-${tool.name}`} gap={1}>
          <HStack justify="between" align="center" gap={2}>
            <Text type="code" size="xsm" maxLines={1}>{tool.name || 'tool'}</Text>
            <Badge
              label={statusLabel(tool.state)}
              variant={tool.state === 'error' ? 'error' : tool.state === 'running' ? 'warning' : 'success'}
            />
          </HStack>
          {toolOutput(tool) ? (
            <Text type="code" size="xsm" color="secondary" maxLines={4}>{toolOutput(tool)}</Text>
          ) : null}
        </VStack>
      ))}
    </VStack>
  );
}
