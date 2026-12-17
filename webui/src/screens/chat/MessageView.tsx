/**
 * MessageView.tsx — one conversation turn, rendered with the Astryx chat
 * primitives (bubble, metadata, tool-call cards, markdown body).
 *
 * Rows are memoized: a stream delta updates only StreamView, never the whole
 * transcript (older turns carry long Markdown and dozens of tool cards, so
 * re-rendering them at token rate was the "web freezes while replying" bug).
 */

import { memo, useState, type ReactNode } from 'react';
import {
  ChatMessage,
  ChatMessageBubble,
  ChatMessageMetadata,
  ChatToolCalls,
} from '@astryxdesign/core/Chat';
import { Avatar } from '@astryxdesign/core/Avatar';
import { Markdown } from '@astryxdesign/core/Markdown';
import { Text } from '@astryxdesign/core/Text';
import { Timestamp } from '@astryxdesign/core/Timestamp';
import { Collapsible } from '@astryxdesign/core/Collapsible';
import { HStack } from '@astryxdesign/core/Layout';
import { t } from '../../i18n';
import type { ChatMessage as ChatMessageData, ToolCall } from '../../state/store';

function toolStatus(value: unknown): 'complete' | 'running' | 'error' | undefined {
  const state = String(value || '').toLowerCase();
  if (['done', 'complete', 'ok', 'success'].includes(state)) return 'complete';
  if (['error', 'failed', 'fail'].includes(state)) return 'error';
  if (['running', 'pending', 'started'].includes(state)) return 'running';
  return undefined;
}

/** Collapsed, secondary rendering of the model's reasoning. */
function ThinkingBlock({ text, isLive }: { text: string; isLive?: boolean }): ReactNode {
  const thinking = String(text || '').trim();
  const [isOpen, setIsOpen] = useState(false);
  if (!thinking) return null;
  // The reasoning is prose: keep the author's paragraph breaks and scroll it
  // inside a bounded box instead of clamping the tail away.
  const preview = thinking.split('\n').find((line) => line.trim()) || '';
  return (
    <Collapsible
      trigger={(
        <HStack gap={1.5} align="center" className="sfo-thinking-trigger">
          <span className="sfo-thinking-label">
            <Text size="xsm" color="secondary">
              {isLive ? t('chat.thinking.live') : t('chat.thinking.title')}
            </Text>
          </span>
          <span className="sfo-thinking-label">
            <Text size="xsm" color="secondary">
              {t(isOpen ? 'chat.thinking.chars_open' : 'chat.thinking.chars', { n: thinking.length })}
            </Text>
          </span>
          {!isOpen && preview ? (
            // The preview shrinks and ellipsizes in the leftover row width; it
            // must never squeeze the labels into a vertical stack.
            <span className="sfo-thinking-preview">
              <Text size="xsm" color="secondary" maxLines={1}>{preview}</Text>
            </span>
          ) : null}
        </HStack>
      )}
      defaultIsOpen={false}
      onOpenChange={(next) => setIsOpen(Boolean(next))}
    >
      <div className="sfo-thinking">{thinking}</div>
    </Collapsible>
  );
}

function ToolCards({ calls }: { calls: ToolCall[] }): ReactNode {
  return (
    <ChatToolCalls
      calls={calls.map((call) => ({
        name: String(call.tool || call.name || 'tool'),
        target: call.args ? JSON.stringify(call.args) : undefined,
        status: toolStatus(call.state),
        duration: typeof call.duration_ms === 'number' ? `${call.duration_ms}ms` : undefined,
      }))}
    />
  );
}

export const MessageView = memo(function MessageView({ message }: { message: ChatMessageData }): ReactNode {
  const isUser = message.role === 'user';
  const tools = Array.isArray(message.meta?.tools) ? (message.meta.tools as ToolCall[]) : [];
  const reasoning = String((message.meta as Record<string, unknown> | undefined)?.reasoning || '');
  return (
    <ChatMessage
      sender={isUser ? 'user' : 'assistant'}
      avatar={(
        <Avatar
          name={isUser ? t('chat.me') : t('chat.assistant')}
          size="sm"
        />
      )}
    >
      {!isUser ? <ThinkingBlock text={reasoning} /> : null}
      {tools.length > 0 ? <ToolCards calls={tools} /> : null}
      <ChatMessageBubble
        variant={isUser ? 'filled' : 'ghost'}
        metadata={(
          <ChatMessageMetadata
            timestamp={<Timestamp value={Math.floor(Number(message.ts) / 1000)} format="time" />}
          />
        )}
      >
        <Markdown density="compact">{String(message.text || '')}</Markdown>
      </ChatMessageBubble>
    </ChatMessage>
  );
});

/** The ephemeral assistant draft while tokens are still arriving. */
export function StreamView({ text, steps, reasoning }:
{ text: string; steps?: ToolCall[]; reasoning?: string }): ReactNode {
  const live = steps || [];
  const thinking = String(reasoning || '').trim();
  return (
    <ChatMessage
      sender="assistant"
      avatar={<Avatar name={t('chat.assistant')} size="sm" />}
    >
      {/* Same order as the final MessageView: thinking, then tool cards, then
          the answer.  Rendering tool cards first while streaming made the
          block jump to the other side once the turn was persisted. */}
      <ThinkingBlock text={thinking} isLive />
      {live.length ? <ToolCards calls={live} /> : null}
      <ChatMessageBubble
        variant="ghost"
        metadata={<ChatMessageMetadata footer={t('chat.stream.live')} />}
      >
        {text
          ? <Markdown density="compact">{text}</Markdown>
          : <Text size="sm" color="secondary">{t('chat.typing')}…</Text>}
      </ChatMessageBubble>
    </ChatMessage>
  );
}

/** The "thinking" placeholder before the first token arrives. */
export function TypingView(): ReactNode {
  return (
    <ChatMessage
      sender="assistant"
      avatar={<Avatar name={t('chat.assistant')} size="sm" />}
    >
      <ChatMessageBubble variant="ghost">
        <Text size="sm" color="secondary">{t('chat.typing')}…</Text>
      </ChatMessageBubble>
    </ChatMessage>
  );
}
