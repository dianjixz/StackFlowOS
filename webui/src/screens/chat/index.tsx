/**
 * chat — the home surface: the conversation with the system operator, plus the
 * live work panel (projects · agents · events) when there is room for it.
 *
 * The conversation supports multiple topics (threads).  Each topic has its own
 * transcript, rolling summary and token usage; the header's topic menu creates,
 * switches, renames, archives and deletes them.  The backend allows one reply
 * per topic, so a background topic can keep working while another is on screen.
 */

import { useEffect, useRef, useState, type ReactNode } from 'react';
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
import { Badge } from '@astryxdesign/core/Badge';
import { Banner } from '@astryxdesign/core/Banner';
import { StatusDot } from '@astryxdesign/core/StatusDot';
import { AlertDialog } from '@astryxdesign/core/AlertDialog';
import { Dialog, DialogHeader } from '@astryxdesign/core/Dialog';
import { TextInput } from '@astryxdesign/core/TextInput';
import {
  DropdownMenu,
  DropdownMenuDivider,
  DropdownMenuItem,
} from '@astryxdesign/core/DropdownMenu';
import {
  ChatComposer,
  ChatComposerInput,
  ChatLayout,
  ChatMessageList,
} from '@astryxdesign/core/Chat';
import { useMediaQuery } from '@astryxdesign/core/hooks';
import {
  ChatBubbleLeftRightIcon,
  PlusIcon,
} from '@heroicons/react/24/outline';
import { api } from '../../api/client';
import { t } from '../../i18n';
import {
  addLocalChat,
  applyChatHistory,
  clearChatSteps,
  loadState,
  removeChatMessage,
  useStore,
  type ChatHistoryPayload,
  type ChatMessage,
  type ChatThread,
  type SfoState,
  type ToolCall,
} from '../../state/store';
import { clip } from '../../ui/format';
import { toastError } from '../../ui/toast';
import type { ScreenProps } from '../types';
import { MessageView, StreamView, TypingView } from './MessageView';
import { WorkPanel } from './WorkPanel';

const SUGGESTION_KEYS = ['snake', 'progress', 'approvals', 'about'] as const;
/** Messages rendered on first paint; older turns load on demand. */
const MESSAGE_WINDOW = 30;

const selMessages = (s: SfoState): ChatMessage[] => s.chat;
const selThreads = (s: SfoState): ChatThread[] => s.chatThreads;
const selActiveThreadId = (s: SfoState): string | null => s.chatActiveThreadId;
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
  const threads = useStore(selThreads);
  const activeThreadId = useStore(selActiveThreadId);
  const stream = useStore(selStream);
  const typing = useStore(selTyping);
  const config = useStore(selConfig);
  const sse = useStore(selSse);
  const chatSteps = useStore(selChatSteps);
  const isWide = useMediaQuery('(min-width: 1180px)');

  const activeThread = threads.find((thread) => thread.id === activeThreadId) || null;
  const archived = Boolean(activeThread?.archived);
  const activeTitle = activeThread?.title?.trim() || t('chat.threads.untitled');

  // Drafts are per topic: switching topics must not carry text into another
  // conversation, and switching back should still find what was typed.
  const draftKey = activeThreadId || 'active';
  const [drafts, setDrafts] = useState<Record<string, string>>({});
  const draft = drafts[draftKey] ?? '';
  const setDraftFor = (key: string, value: string): void => {
    setDrafts((prev) => ({ ...prev, [key]: value }));
  };

  const [sending, setSending] = useState(false);
  // Local turn state: set when a send starts, cleared when the reply lands.
  // `serverBusy` covers a page reload in the middle of a turn (the snapshot
  // ends on the user message, so there is no stream to infer it from).
  const [pendingSince, setPendingSince] = useState<number | null>(null);
  const [serverBusy, setServerBusy] = useState(false);
  const [visibleCount, setVisibleCount] = useState(MESSAGE_WINDOW);
  const [threadBusy, setThreadBusy] = useState(false);
  const [renameOpen, setRenameOpen] = useState(false);
  const [renameValue, setRenameValue] = useState('');
  const [renameError, setRenameError] = useState('');
  const [deleteOpen, setDeleteOpen] = useState(false);

  const activeIdRef = useRef<string | null>(activeThreadId);
  useEffect(() => { activeIdRef.current = activeThreadId; }, [activeThreadId]);

  const busy = sending || pendingSince !== null || stream.active || typing
    || serverBusy || Boolean(activeThread?.busy);
  const olderCount = Math.max(0, messages.length - visibleCount);
  const visibleMessages = olderCount > 0 ? messages.slice(-visibleCount) : messages;
  const loadOlder = (): void => {
    setVisibleCount((count) => Math.min(messages.length, count + MESSAGE_WINDOW));
  };

  useEffect(() => {
    let alive = true;
    const requestedThreadId = activeThreadId;
    // The snapshot only carries the most recent 80 messages; pull up to 200
    // for the active topic and merge them without dropping SSE arrivals.  A
    // response for a topic that is no longer active is ignored by the helper.
    api.getChat(200, activeThreadId || undefined)
      .then((data) => {
        if (!alive) return;
        const result = applyChatHistory(data as ChatHistoryPayload, requestedThreadId);
        if (result.accepted) setServerBusy(Boolean(result.busy));
      })
      .catch(() => { /* the stream itself is the primary liveness source */ });
    return () => { alive = false; };
  }, [sse, activeThreadId]);

  useEffect(() => {
    // Switching topics resets the local window/turn state; the store already
    // dropped the old stream and replaced the transcript for a real switch
    // (calling resetStream here could race the new topic's first delta).
    setVisibleCount(MESSAGE_WINDOW);
    setPendingSince(null);
    // The new topic's history response carries its own busy flag; don't keep
    // the previous topic's busy/Stop state while it loads.
    setServerBusy(false);
  }, [activeThreadId]);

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
    const key = draftKey;
    const threadId = activeThreadId || undefined;
    const sameThread = (): boolean => (threadId
      ? activeIdRef.current === threadId
      : !activeIdRef.current);
    const since = Date.now();
    setSending(true);
    setPendingSince(since);
    setServerBusy(true);
    setDraftFor(key, '');
    clearChatSteps();
    const tempId = `tmp-${Date.now()}-${Math.random().toString(16).slice(2, 6)}`;
    addLocalChat({ id: tempId, role: 'user', text: value, ts: since });
    try {
      const data = await api.sendChat(value, threadId) as {
        message?: ChatMessage; message_id?: string;
      };
      if (sameThread()) {
        removeChatMessage(tempId);
        if (data && data.message) {
          addLocalChat(data.message);
          setPendingSince(Number(data.message.ts) || since);
        } else if (data && data.message_id) {
          addLocalChat({ id: data.message_id, role: 'user', text: value, ts: since });
        }
      }
    } catch (error) {
      if (sameThread()) {
        removeChatMessage(tempId);
        setPendingSince(null);
        setServerBusy(false);
        setDraftFor(key, value);
      }
      toastError(error);
    } finally {
      setSending(false);
    }
  }

  async function stop(): Promise<void> {
    try {
      await api.cancelChat(activeThreadId || undefined);
    } catch (error) {
      toastError(error);
    } finally {
      setPendingSince(null);
      setServerBusy(false);
    }
  }

  async function runThreadAction(action: () => Promise<unknown>): Promise<boolean> {
    if (threadBusy) return false;
    setThreadBusy(true);
    try {
      await action();
      await loadState();
      return true;
    } catch (error) {
      toastError(error);
      return false;
    } finally {
      setThreadBusy(false);
    }
  }

  async function createThread(): Promise<void> {
    await runThreadAction(() => api.createChatThread());
  }

  async function switchThread(id: string): Promise<void> {
    if (!id || id === activeThreadId || threadBusy) return;
    await runThreadAction(() => api.activateChatThread(id));
  }

  function openRename(): void {
    setRenameValue(activeThread?.title || '');
    setRenameError('');
    setRenameOpen(true);
  }

  async function submitRename(): Promise<void> {
    const value = renameValue.trim();
    if (!value) {
      setRenameError(t('chat.threads.rename.empty'));
      return;
    }
    if (!activeThreadId) return;
    const ok = await runThreadAction(
      () => api.updateChatThread(activeThreadId, { title: value }));
    if (ok) {
      setRenameOpen(false);
      setRenameError('');
    }
  }

  async function toggleArchive(): Promise<void> {
    if (!activeThreadId || !activeThread || threadBusy) return;
    await runThreadAction(
      () => api.updateChatThread(activeThreadId, { archived: !activeThread.archived }));
  }

  async function confirmDelete(): Promise<void> {
    if (!activeThreadId || threadBusy) return;
    const ok = await runThreadAction(() => api.deleteChatThread(activeThreadId));
    if (ok) setDeleteOpen(false);
  }

  const sseVariant = sse === 'live' ? 'success' : sse === 'offline' ? 'neutral' : 'warning';

  const liveThreads = [...threads]
    .filter((thread) => !thread.archived)
    .sort((a, b) => (Number(Boolean(b.active)) - Number(Boolean(a.active)))
      || ((b.updated_at || 0) - (a.updated_at || 0)));
  const archivedThreads = threads
    .filter((thread) => thread.archived)
    .sort((a, b) => (b.updated_at || 0) - (a.updated_at || 0));

  const titleOf = (thread: ChatThread): string =>
    thread.title?.trim() || t('chat.threads.untitled');
  const threadDescription = (thread: ChatThread): string => {
    const parts = [t('chat.threads.messages', { n: thread.message_count })];
    if (thread.busy) parts.push(t('chat.threads.busy'));
    return parts.join(' · ');
  };
  const threadItem = (thread: ChatThread): ReactNode => (
    <DropdownMenuItem
      key={thread.id}
      label={titleOf(thread)}
      description={threadDescription(thread)}
      endContent={thread.active
        ? <Badge label={t('chat.threads.current')} variant="info" />
        : undefined}
      onClick={() => { void switchThread(thread.id); }}
    />
  );

  const topicMenu = (
    <DropdownMenu
      button={{
        label: clip(activeTitle, 22),
        variant: 'secondary',
        size: 'sm',
        icon: <ChatBubbleLeftRightIcon width={16} height={16} />,
        isDisabled: threadBusy,
      }}
    >
      {liveThreads.map(threadItem)}
      {archivedThreads.length ? (
        <>
          <DropdownMenuDivider />
          <DropdownMenuItem
            key="archived-heading"
            label={t('chat.threads.archived_section')}
            isDisabled
          />
          {archivedThreads.map(threadItem)}
        </>
      ) : null}
      <DropdownMenuDivider />
      <DropdownMenuItem
        key="new-topic"
        label={t('chat.threads.new')}
        icon={<PlusIcon width={16} height={16} />}
        onClick={() => { void createThread(); }}
      />
      <DropdownMenuItem
        key="rename-topic"
        label={t('chat.threads.rename')}
        onClick={openRename}
      />
      <DropdownMenuItem
        key="archive-topic"
        label={archived ? t('chat.threads.restore') : t('chat.threads.archive')}
        onClick={() => { void toggleArchive(); }}
      />
      <DropdownMenuItem
        key="delete-topic"
        label={t('chat.threads.delete')}
        variant="destructive"
        onClick={() => setDeleteOpen(true)}
      />
    </DropdownMenu>
  );

  const composer = archived ? (
    <Banner
      status="info"
      container="section"
      title={t('chat.threads.archived_section')}
      description={t('chat.threads.archived_banner')}
      endContent={(
        <Button
          label={t('chat.threads.restore')}
          variant="secondary"
          size="sm"
          isDisabled={threadBusy}
          onClick={() => { void toggleArchive(); }}
        />
      )}
    />
  ) : (
    <ChatComposer
      value={draft}
      onChange={(value) => setDraftFor(draftKey, value)}
      onSubmit={(value) => {
        if (busy) {
          // ChatComposer clears its controlled value right after onSubmit;
          // put the text back so an Enter pressed mid-reply is not lost.
          window.setTimeout(() => setDraftFor(draftKey, value), 0);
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

  const emptyState = archived ? (
    <VStack gap={3} align="center" padding={8}>
      <Heading level={3}>{t('chat.threads.archived_section')}</Heading>
      <Text size="sm" color="secondary" justify="center">
        {t('chat.threads.archived_banner')}
      </Text>
      <Button
        label={t('chat.threads.restore')}
        variant="secondary"
        onClick={() => { void toggleArchive(); }}
      />
    </VStack>
  ) : (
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
    <>
      <Layout
        height="fill"
        content={(
          <VStack height="100%" gap={0}>
            <LayoutHeader hasDivider padding={3} paddingBlockEnd={3} label={t('chat.heading')}>
              <HStack justify="between" align="center" gap={3} wrap="wrap">
                <VStack gap={1}>
                  <HStack gap={2} align="center" wrap="wrap">
                    <Heading level={2}>{t('chat.heading')}</Heading>
                    {topicMenu}
                    <Button
                      label={t('chat.threads.new')}
                      variant="secondary"
                      size="sm"
                      icon={<PlusIcon width={16} height={16} />}
                      isDisabled={threadBusy}
                      onClick={() => { void createThread(); }}
                    />
                  </HStack>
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
      <Dialog
        isOpen={renameOpen}
        onOpenChange={(open) => {
          setRenameOpen(open);
          if (!open) setRenameError('');
        }}
        purpose="form"
        width={440}
        padding={5}
      >
        <VStack gap={4}>
          <DialogHeader
            title={t('chat.threads.rename.title')}
            subtitle={t('chat.threads.rename.hint')}
            onOpenChange={(open) => {
              setRenameOpen(open);
              if (!open) setRenameError('');
            }}
          />
          <TextInput
            label={t('chat.threads.rename.label')}
            value={renameValue}
            onChange={(value) => { setRenameValue(value); setRenameError(''); }}
            placeholder={t('chat.threads.rename.placeholder')}
            status={renameError ? { type: 'error', message: renameError } : undefined}
            width="100%"
          />
          <HStack justify="end" gap={2}>
            <Button
              label={t('common.cancel')}
              variant="ghost"
              isDisabled={threadBusy}
              onClick={() => { setRenameOpen(false); setRenameError(''); }}
            />
            <Button
              label={t('common.save')}
              variant="primary"
              isLoading={threadBusy}
              onClick={() => { void submitRename(); }}
            />
          </HStack>
        </VStack>
      </Dialog>
      <AlertDialog
        isOpen={deleteOpen}
        onOpenChange={setDeleteOpen}
        title={t('chat.threads.delete.title')}
        description={t('chat.threads.delete.text', { title: activeTitle })}
        actionLabel={t('chat.threads.delete.confirm')}
        cancelLabel={t('common.cancel')}
        actionVariant="destructive"
        isActionLoading={threadBusy}
        onAction={() => { void confirmDelete(); }}
      />
    </>
  );
}
