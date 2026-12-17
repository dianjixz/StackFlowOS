/**
 * chat — the home surface: the conversation with the system operator, plus the
 * live work panel (projects · agents · events) when there is room for it.
 *
 * The chat itself is Astryx `ChatLayout` / `ChatMessage*` / `ChatComposer`; the
 * panel is a set of cards and lists that link into the full screens.
 */

import { useEffect, useState, type ReactNode } from 'react';
import {
  HStack,
  Layout,
  LayoutHeader,
  LayoutPanel,
  StackItem,
  VStack,
} from '@astryxdesign/core/Layout';
import { Heading, Text } from '@astryxdesign/core/Text';
import { Button } from '@astryxdesign/core/Button';
import { StatusDot } from '@astryxdesign/core/StatusDot';
import {
  ChatComposer,
  ChatComposerInput,
  ChatLayout,
  ChatMessageList,
} from '@astryxdesign/core/Chat';
import { useMediaQuery } from '@astryxdesign/core/hooks';
import { api } from '../../api/client';
import { t } from '../../i18n';
import {
  addLocalChat,
  clearChatSteps,
  removeChatMessage,
  useStore,
  type ChatMessage,
  type SfoState,
  type ToolCall,
} from '../../state/store';
import { toastError } from '../../ui/toast';
import type { ScreenProps } from '../types';
import { MessageView, StreamView, TypingView } from './MessageView';
import { WorkPanel } from './WorkPanel';

const SUGGESTION_KEYS = ['snake', 'progress', 'approvals', 'about'] as const;
/** Messages rendered on first paint; older turns load on demand. */
const MESSAGE_WINDOW = 30;

const selMessages = (s: SfoState): ChatMessage[] => s.chat;
const selStream = (s: SfoState): SfoState['stream'] => s.stream;
const selTyping = (s: SfoState): boolean => s.typing;
const selConfig = (s: SfoState): SfoState['config'] => s.config;
const selSse = (s: SfoState): SfoState['sse'] => s.sse;
const selChatSteps = (s: SfoState): SfoState['chatSteps'] => s.chatSteps;

/** Live `chat.step` rows → the same shape `MessageView` renders for meta.tools. */
function stepsForView(steps: SfoState['chatSteps']): ToolCall[] {
  return steps.map((step) => ({
    tool: step.tool,
    name: step.tool,
    args: { summary: step.summary },
    state: step.ok ? 'done' : 'error',
  }));
}

export default function ChatScreen(_props: ScreenProps): ReactNode {
  const messages = useStore(selMessages);
  const stream = useStore(selStream);
  const typing = useStore(selTyping);
  const config = useStore(selConfig);
  const sse = useStore(selSse);
  const chatSteps = useStore(selChatSteps);
  const isWide = useMediaQuery('(min-width: 1180px)');
  const [draft, setDraft] = useState('');
  const [sending, setSending] = useState(false);
  // Local turn state: set when a send starts, cleared when the reply lands.
  // `serverBusy` covers a page reload in the middle of a turn (the snapshot
  // ends on the user message, so there is no stream to infer it from).
  const [pendingSince, setPendingSince] = useState<number | null>(null);
  const [serverBusy, setServerBusy] = useState(false);
  const [visibleCount, setVisibleCount] = useState(MESSAGE_WINDOW);

  const busy = sending || pendingSince !== null || stream.active || typing || serverBusy;
  const olderCount = Math.max(0, messages.length - visibleCount);
  const visibleMessages = olderCount > 0 ? messages.slice(-visibleCount) : messages;
  const loadOlder = (): void => {
    setVisibleCount((count) => Math.min(messages.length, count + MESSAGE_WINDOW));
  };

  useEffect(() => {
    let alive = true;
    api.getChat(1)
      .then((data) => { if (alive) setServerBusy(Boolean((data as { busy?: boolean }).busy)); })
      .catch(() => { /* the stream itself is the primary liveness source */ });
    return () => { alive = false; };
  }, [sse]);

  useEffect(() => {
    const last = messages[messages.length - 1];
    if (!last || last.role !== 'assistant') return;
    if (pendingSince !== null && Number(last.ts) >= pendingSince) setPendingSince(null);
    setServerBusy(false);
  }, [messages, pendingSince]);

  const provider = String(config?.llm?.provider || '');
  const model = String(config?.llm?.model || 'OpenAI');
  const subtitle = sending
    ? t('chat.sub.sending')
    : sse === 'reconnecting' ? t('chat.sub.reconnecting')
      : provider === 'openai' ? t('chat.sub.openai', { model })
        : provider === 'mock' ? t('chat.sub.mock')
          : t('chat.sub.waiting');

  async function send(text: string): Promise<void> {
    const value = String(text || '').trim();
    if (!value || busy) return;
    const since = Date.now();
    setSending(true);
    setPendingSince(since);
    setServerBusy(true);
    setDraft('');
    clearChatSteps();
    const tempId = `tmp-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`;
    addLocalChat({ id: tempId, role: 'user', text: value, ts: since });
    try {
      const data = await api.sendChat(value) as { message?: ChatMessage; message_id?: string };
      removeChatMessage(tempId);
      if (data && data.message) {
        addLocalChat(data.message);
        setPendingSince(Number(data.message.ts) || since);
      }
      else if (data && data.message_id) {
        addLocalChat({ id: data.message_id, role: 'user', text: value, ts: since });
      }
    } catch (error) {
      removeChatMessage(tempId);
      setPendingSince(null);
      setServerBusy(false);
      setDraft(value);
      toastError(error);
    } finally {
      setSending(false);
    }
  }

  async function stop(): Promise<void> {
    try {
      await api.cancelChat();
    } catch (error) {
      toastError(error);
    } finally {
      setPendingSince(null);
      setServerBusy(false);
    }
  }

  const sseVariant = sse === 'live' ? 'success' : sse === 'offline' ? 'neutral' : 'warning';

  const composer = (
    <ChatComposer
      value={draft}
      onChange={setDraft}
      onSubmit={(value) => {
        if (busy) {
          // ChatComposer clears its controlled value right after onSubmit;
          // put the text back so an Enter pressed mid-reply is not lost.
          window.setTimeout(() => setDraft(value), 0);
          return;
        }
        void send(value);
      }}
      onStop={() => { void stop(); }}
      isStopShown={busy}
      placeholder={busy ? t('chat.placeholder_busy') : t('chat.input.placeholder')}
      input={<ChatComposerInput />}
      isDisabled={sending}
      status={sse === 'reconnecting'
        ? { type: 'warning', message: t('chat.sub.reconnecting') }
        : undefined}
      footerActions={<Text size="xsm" color="secondary">{t('chat.hint')}</Text>}
    />
  );

  const emptyState = (
    <VStack gap={3} align="center" padding={8}>
      <Heading level={3}>{t('chat.empty.title')}</Heading>
      <Text size="sm" color="secondary" justify="center">{t('chat.empty.text')}</Text>
      <HStack gap={2} wrap="wrap" justify="center">
        {SUGGESTION_KEYS.map((key) => (
          <Button
            key={key}
            label={t(`chat.suggestion.${key}.label`)}
            variant="secondary"
            size="sm"
            onClick={() => { void send(t(`chat.suggestion.${key}.text`)); }}
          />
        ))}
      </HStack>
    </VStack>
  );

  return (
    <Layout
      height="fill"
      content={(
        <VStack height="100%" gap={0}>
          <LayoutHeader hasDivider padding={3} paddingBlockEnd={3} label={t('chat.heading')}>
            <HStack justify="between" align="center" gap={3} wrap="wrap">
              <VStack gap={0.5}>
                <Heading level={2}>{t('chat.heading')}</Heading>
                <Text size="sm" color="secondary">{subtitle}</Text>
              </VStack>
              <HStack gap={1.5} align="center">
                <StatusDot
                  variant={sseVariant}
                  label={t('shell.connection')}
                  isPulsing={sse === 'live'}
                />
                <Text size="xsm" color="secondary">{t(`sse.${sse}`)}</Text>
              </HStack>
            </HStack>
          </LayoutHeader>
          <StackItem size="fill">
            <ChatLayout
              className="sfo-chat-fill"
              density="balanced"
              composer={composer}
              emptyState={emptyState}
            >
              <ChatMessageList
                isStreaming={busy}
                scrollToTopAction={olderCount > 0 ? async () => { loadOlder(); } : undefined}
              >
                {olderCount > 0 ? (
                  <HStack justify="center" paddingBlock={2}>
                    <Button
                      label={t('chat.load_older', { n: olderCount })}
                      variant="secondary"
                      size="sm"
                      onClick={loadOlder}
                    />
                  </HStack>
                ) : null}
                {visibleMessages.map((message) => <MessageView key={message.id} message={message} />)}
                {stream.active ? (
                  <StreamView
                    text={stream.text}
                    steps={stepsForView(chatSteps)}
                    reasoning={stream.reasoning}
                  />
                ) : null}
                {!stream.active && chatSteps.length ? (
                  <StreamView text="" steps={stepsForView(chatSteps)} />
                ) : null}
                {typing && !stream.active ? <TypingView /> : null}
              </ChatMessageList>
            </ChatLayout>
          </StackItem>
        </VStack>
      )}
      end={isWide ? (
        <LayoutPanel
          width={400}
          hasDivider
          padding={0}
          label={t('chat.panel.title')}
        >
          <WorkPanel />
        </LayoutPanel>
      ) : undefined}
    />
  );
}
