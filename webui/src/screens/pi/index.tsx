/**
 * pi screen — `#/pi` (project picker) and `#/pi/<project>` (one pi session).
 *
 * Layout mirrors the Agent conversation: a page header, the Astryx chat surface
 * with a composer dock, and a context panel (session, model, process, audit).
 * Every string lives in `src/i18n/keys/pi.ts`.  This screen is operator-only
 * on the backend; `useCanWrite()` hides the composer for a viewer instead of
 * letting them hit 403s.
 */

import { memo, useMemo, useState, type ReactNode } from 'react';
import {
  HStack,
  Layout,
  LayoutContent,
  LayoutPanel,
  StackItem,
  VStack,
} from '@astryxdesign/core/Layout';
import { Heading, Text } from '@astryxdesign/core/Text';
import { Button } from '@astryxdesign/core/Button';
import { Banner } from '@astryxdesign/core/Banner';
import { Badge } from '@astryxdesign/core/Badge';
import { Card } from '@astryxdesign/core/Card';
import { EmptyState } from '@astryxdesign/core/EmptyState';
import { StatusDot } from '@astryxdesign/core/StatusDot';
import { Spinner } from '@astryxdesign/core/Spinner';
import { Markdown } from '@astryxdesign/core/Markdown';
import { Selector } from '@astryxdesign/core/Selector';
import { useMediaQuery } from '@astryxdesign/core/hooks';
import { Collapsible } from '@astryxdesign/core/Collapsible';
import { MetadataList, MetadataListItem } from '@astryxdesign/core/MetadataList';
import { Avatar } from '@astryxdesign/core/Avatar';
import { Timestamp } from '@astryxdesign/core/Timestamp';
import {
  ChatComposer,
  ChatLayout,
  ChatMessage,
  ChatMessageBubble,
  ChatMessageList,
  ChatMessageMetadata,
  ChatSystemMessage,
} from '@astryxdesign/core/Chat';
import {
  ArrowLeftIcon,
  ArrowPathIcon,
  CommandLineIcon,
  NoSymbolIcon,
  PlusIcon,
  SparklesIcon,
  StopIcon,
} from '@heroicons/react/24/outline';
import { t } from '../../i18n';
import { useStore, type Project, type SfoState } from '../../state/store';
import { useCanWrite } from '../../session';
import { navigate } from '../../shell/router';
import { clip } from '../../ui/format';
import type { ScreenProps } from '../types';
import { UiRequestCard } from './UiRequestCard';
import { ToolAuditList, ToolGroup } from './ToolCards';
import { usePiSession } from './usePiSession';
import type { PiMessage } from './types';

const selProjects = (s: SfoState): Project[] => s.projects;

/* ------------------------------------------------------------------ */
/* messages                                                            */
/* ------------------------------------------------------------------ */

/** pi's thinking is a side channel: collapsed, secondary, never the answer. */
function PiThinking({ text }: { text: string }): ReactNode {
  const thinking = String(text || '').trim();
  const [isOpen, setIsOpen] = useState(false);
  if (!thinking) return null;
  const preview = thinking.split('\n').find((line) => line.trim()) || '';
  return (
    <Collapsible
      trigger={(
        <HStack gap={1.5} align="center" className="sfo-thinking-trigger">
          <span className="sfo-thinking-label">
            <Text size="xsm" color="secondary">{t('pi.thinking')}</Text>
          </span>
          <span className="sfo-thinking-label">
            <Text size="xsm" color="secondary">
              {t(isOpen ? 'pi.thinking.chars_open' : 'pi.thinking.chars', { n: thinking.length })}
            </Text>
          </span>
          {!isOpen && preview ? (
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

const MessageRow = memo(function MessageRow({ message }: { message: PiMessage }): ReactNode {
  if (message.role === 'system') {
    return <ChatSystemMessage key={message.id}>{clip(message.text, 400)}</ChatSystemMessage>;
  }
  const isUser = message.role === 'user';
  return (
    <ChatMessage
      key={message.id}
      sender={isUser ? 'user' : 'assistant'}
      avatar={<Avatar name={isUser ? t('chat.me') : t('pi.title')} size="sm" />}
    >
      {!isUser ? <PiThinking text={message.thinking} /> : null}
      {!isUser ? <ToolGroup tools={message.tools} /> : null}
      <ChatMessageBubble
        variant={isUser ? 'filled' : 'ghost'}
        metadata={(
          <ChatMessageMetadata
            timestamp={<Timestamp value={Math.floor(message.ts / 1000)} format="time" />}
          />
        )}
      >
        {message.text
          ? <Markdown density="compact">{message.text}</Markdown>
          : <Text size="sm" color="secondary">{t('pi.tool.empty')}</Text>}
      </ChatMessageBubble>
    </ChatMessage>
  );
});

/* ------------------------------------------------------------------ */
/* project picker                                                      */
/* ------------------------------------------------------------------ */

function PiProjectPicker(): ReactNode {
  const projects = useStore(selProjects);
  const live = projects.filter((project) => String(project.status || '') !== 'archived');
  return (
    <VStack gap={4} padding={4}>
      <VStack gap={1}>
        <Heading level={2}>{t('pi.projects.title')}</Heading>
        <Text size="sm" color="secondary">{t('pi.projects.text')}</Text>
      </VStack>
      {live.length ? (
        <VStack gap={2}>
          {live.map((project) => (
            <Card key={project.id} padding={3}>
              <HStack justify="between" align="center" gap={3} wrap="wrap">
                <VStack gap={1}>
                  <Text type="label" weight="semibold">{project.name || project.id}</Text>
                  <Text size="xsm" color="secondary" maxLines={2}>
                    {clip(project.goal || project.workspace || project.id, 120)}
                  </Text>
                </VStack>
                <Button
                  label={t('pi.open')}
                  variant="primary"
                  icon={<CommandLineIcon width={16} height={16} />}
                  onClick={() => navigate(`pi/${project.id}`)}
                />
              </HStack>
            </Card>
          ))}
        </VStack>
      ) : (
        <Card padding={4}>
          <EmptyState
            icon={<CommandLineIcon width={40} height={40} />}
            title={t('pi.projects.title')}
            description={t('pi.projects.empty')}
            headingLevel={3}
            actions={<Button label={t('nav.projects')} variant="secondary" onClick={() => navigate('projects')} />}
          />
        </Card>
      )}
    </VStack>
  );
}

/* ------------------------------------------------------------------ */
/* aside                                                               */
/* ------------------------------------------------------------------ */

function SessionCard({ session }: { session: Record<string, unknown> }): ReactNode {
  const model = (session.model || {}) as Record<string, unknown>;
  const modelName = String(model.name || model.id || '—');
  return (
    <Card padding={3}>
      <VStack gap={2}>
        <Text type="label" weight="semibold">{t('pi.aside.session')}</Text>
        <MetadataList label={{ position: 'start', width: 92 }}>
          <MetadataListItem label={t('pi.aside.session.id')}>
            <Text type="code" size="xsm" maxLines={1}>{String(session.sessionId || '—')}</Text>
          </MetadataListItem>
          <MetadataListItem label={t('pi.aside.model')}>{clip(modelName, 32)}</MetadataListItem>
          <MetadataListItem label={t('pi.aside.thinking')}>{String(session.thinkingLevel || '—')}</MetadataListItem>
          <MetadataListItem label={t('pi.aside.session.messages')}>{String(session.messageCount ?? '—')}</MetadataListItem>
          <MetadataListItem label={t('pi.aside.session.pending')}>{String(session.pendingMessageCount ?? 0)}</MetadataListItem>
          <MetadataListItem label={t('pi.aside.session.file')}>
            <Text type="code" size="xsm" maxLines={2}>{clip(String(session.sessionFile || '—'), 90)}</Text>
          </MetadataListItem>
        </MetadataList>
      </VStack>
    </Card>
  );
}

function ProcessCard({ projectId, status }: {
  projectId: string;
  status: ReturnType<typeof usePiSession>['status'];
}): ReactNode {
  const process = status?.processes?.find((row) => row.project_id === projectId);
  return (
    <Card padding={3}>
      <VStack gap={2}>
        <HStack justify="between" align="center">
          <Text type="label" weight="semibold">{t('pi.aside.process')}</Text>
          <StatusDot
            variant={process?.alive ? 'success' : 'neutral'}
            label={process?.alive ? 'online' : 'idle'}
          />
        </HStack>
        {process ? (
          <MetadataList label={{ position: 'start', width: 72 }}>
            <MetadataListItem label={t('pi.aside.process.pid')}>{String(process.pid ?? '—')}</MetadataListItem>
            <MetadataListItem label={t('pi.aside.process.idle')}>{`${Math.round(process.idle_s)}s`}</MetadataListItem>
            {process.stderr_tail?.length ? (
              <MetadataListItem label={t('pi.aside.process.stderr')}>
                <Text type="code" size="xsm" maxLines={4}>{clip(process.stderr_tail.join('\n'), 400)}</Text>
              </MetadataListItem>
            ) : null}
          </MetadataList>
        ) : (
          <Text size="sm" color="secondary">{t('pi.aside.process.none')}</Text>
        )}
      </VStack>
    </Card>
  );
}

/* ------------------------------------------------------------------ */
/* session                                                             */
/* ------------------------------------------------------------------ */

function PiProjectMissing({ projectId }: { projectId: string }): ReactNode {
  return (
    <VStack gap={3} padding={4}>
      <HStack gap={2} align="center">
        <Button
          label={t('pi.back')}
          variant="ghost"
          size="sm"
          icon={<ArrowLeftIcon width={16} height={16} />}
          onClick={() => navigate('pi')}
        />
        <Heading level={2}>{projectId}</Heading>
      </HStack>
      <Card padding={4}>
        <EmptyState
          icon={<CommandLineIcon width={40} height={40} />}
          title={t('pi.projects.missing')}
          description={t('pi.projects.text')}
          headingLevel={3}
          actions={<Button label={t('pi.projects.title')} variant="secondary" onClick={() => navigate('pi')} />}
        />
      </Card>
    </VStack>
  );
}

function PiSessionLive({ projectId, project }: { projectId: string; project: Project }): ReactNode {
  const canWrite = useCanWrite();
  // Same responsive rule as the main/Agent chat: below 1180px the 340px
  // context panel squeezed the conversation and composer into ~300px.
  const isWide = useMediaQuery('(min-width: 1180px)');
  const pi = usePiSession(projectId);
  const [composerValue, setComposerValue] = useState('');

  const currentModel = useMemo(() => {
    const model = (pi.session.model || {}) as Record<string, unknown>;
    if (!model.id) return '';
    return `${String(model.provider || '')}/${String(model.id)}`;
  }, [pi.session]);

  // The finished messages never change during a run.  Memoising the *elements*
  // (not just the data) keeps their identity stable, so React bails out of
  // reconciling thousands of chat nodes on every streamed delta.
  const history = useMemo(
    () => pi.messages.map((message) => <MessageRow key={message.id} message={message} />),
    [pi.messages],
  );

  const allTools = useMemo(() => [
    ...pi.messages.flatMap((message) => message.tools),
    ...pi.draft.tools,
  ], [pi.messages, pi.draft.tools]);

  const header = (
    <VStack gap={2} padding={3}>
      <HStack gap={2} align="center" justify="between" wrap="wrap">
        <HStack gap={2} align="center">
          <Button
            label={t('pi.back')}
            variant="ghost"
            size="sm"
            icon={<ArrowLeftIcon width={16} height={16} />}
            onClick={() => navigate('pi')}
          />
          <Heading level={2}>{project?.name || projectId}</Heading>
          <Badge
            label={pi.busy ? t('pi.tool.running') : 'pi'}
            variant={pi.busy ? 'warning' : 'neutral'}
          />
        </HStack>
        <HStack gap={2} align="center" wrap="wrap">
          {pi.models.length ? (
            <Selector
              label={t('pi.action.model')}
              isLabelHidden
              options={pi.models.map((model) => ({
                value: `${model.provider}/${model.id}`,
                label: model.name || `${model.provider}/${model.id}`,
              }))}
              value={currentModel}
              onChange={(value) => {
                const picked = pi.models.find((model) => `${model.provider}/${model.id}` === value);
                if (picked) void pi.setModel(picked);
              }}
              size="sm"
              width={220}
            />
          ) : null}
          <Button
            label={t('pi.action.new_session')}
            variant="primary"
            size="sm"
            icon={<PlusIcon width={16} height={16} />}
            isLoading={pi.resetting}
            isDisabled={!canWrite || pi.busy || pi.loading || pi.unsupported || pi.disabled || pi.cliMissing}
            tooltip={pi.busy ? t('pi.new_session.busy') : undefined}
            onClick={() => { void pi.newSession(); }}
          />
          <Button
            label={t('pi.action.compact')}
            variant="secondary"
            size="sm"
            icon={<SparklesIcon width={16} height={16} />}
            onClick={() => { void pi.compact(); }}
          />
          <Button
            label={t('pi.action.abort')}
            variant="ghost"
            size="sm"
            icon={<StopIcon width={16} height={16} />}
            isDisabled={!canWrite || !pi.busy || pi.resetting}
            onClick={() => { void pi.abort(); }}
          />
          <Button
            label={t('pi.action.refresh')}
            variant="ghost"
            size="sm"
            icon={<ArrowPathIcon width={16} height={16} />}
            onClick={() => { void pi.refresh(); }}
          />
          <Button
            label={t('pi.action.stop')}
            variant="ghost"
            size="sm"
            icon={<NoSymbolIcon width={16} height={16} />}
            onClick={() => { void pi.stopProcess(); }}
          />
        </HStack>
      </HStack>
      <Text size="xsm" color="secondary">{t('pi.subtitle')}</Text>
    </VStack>
  );

  if (pi.unsupported || pi.disabled || pi.cliMissing) {
    return (
      <VStack gap={3} padding={4}>
        {header}
        {pi.cliMissing ? (
          <Banner
            status="error"
            container="section"
            title={t('pi.cli.missing')}
            description={t('pi.unsupported.text')}
          />
        ) : (
          <Banner
            status="info"
            container="section"
            title={t('pi.unsupported.title')}
            description={t('pi.unsupported.text')}
          />
        )}
      </VStack>
    );
  }

  const pendingUi = pi.uiRequests.length;
  const hasDraft = Boolean(pi.draft.text || pi.draft.thinking || pi.draft.tools.length);

  const composer = canWrite ? (
    <VStack gap={2}>
      {pendingUi ? (
        <VStack gap={2}>
          <Text type="label" weight="semibold">{t('pi.ui.pending', { n: pendingUi })}</Text>
          {pi.uiRequests.map((pending) => (
            <UiRequestCard
              key={pending.requestId}
              pending={pending}
              onRespond={(answer) => { void pi.respond(pending, answer); }}
            />
          ))}
        </VStack>
      ) : null}
      <ChatComposer
        value={composerValue}
        onChange={setComposerValue}
        onSubmit={(value) => {
          const next = value;
          setComposerValue('');
          void pi.send(next);
        }}
        onStop={() => { void pi.abort(); }}
        isStopShown={pi.busy}
        placeholder={pi.busy ? t('pi.placeholder_busy') : t('pi.placeholder')}
        isDisabled={pi.sending || pi.loading || pi.resetting}
        status={pi.sse === 'reconnecting'
          ? { type: 'warning', message: t('pi.reconnecting') }
          : undefined}
        footerActions={(
          <HStack gap={2} align="center" wrap="wrap">
            {pi.busy ? <Badge label={t('pi.steer')} variant="info" /> : null}
            {pi.sending ? <Text size="xsm" color="secondary">{t('pi.sending')}</Text> : null}
            <Text size="xsm" color="secondary">{t('pi.warning.title')}</Text>
          </HStack>
        )}
      />
    </VStack>
  ) : (
    <Banner
      status="info"
      container="section"
      title={t('pi.warning.title')}
      description={t('pi.warning.text')}
    />
  );

  let log: ReactNode;
  if (pi.loading) {
    log = (
      <VStack gap={2} align="center" padding={8}>
        <Spinner size="md" />
        <Text color="secondary">{t('pi.loading')}</Text>
      </VStack>
    );
  } else if (!pi.busy && !hasDraft && pi.messages.length === 0 && !pi.error) {
    log = (
      <VStack gap={3} align="center" padding={8}>
        <EmptyState
          icon={<CommandLineIcon width={40} height={40} />}
          title={t('pi.empty.title')}
          description={t('pi.empty.text')}
          headingLevel={3}
        />
      </VStack>
    );
  } else {
    log = (
      <ChatMessageList gap={3} isStreaming={pi.busy}>
        {history}
        {hasDraft ? (
          <ChatMessage
            sender="assistant"
            avatar={<Avatar name={t('pi.title')} size="sm" />}
          >
            <PiThinking text={pi.draft.thinking} />
            <ToolGroup tools={pi.draft.tools} />
            <ChatMessageBubble
              variant="ghost"
              metadata={<ChatMessageMetadata footer={t('chat.stream.live')} />}
            >
              {pi.draft.text
                ? <Markdown density="compact">{clip(pi.draft.text, 24000)}</Markdown>
                : <Text size="sm" color="secondary">{t('chat.typing')}…</Text>}
            </ChatMessageBubble>
          </ChatMessage>
        ) : null}
        {pi.busy && !hasDraft ? (
          <ChatMessage
            sender="assistant"
            avatar={<Avatar name={t('pi.title')} size="sm" />}
          >
            <ChatMessageBubble variant="ghost">
              <Text size="sm" color="secondary">{t('chat.typing')}…</Text>
            </ChatMessageBubble>
          </ChatMessage>
        ) : null}
      </ChatMessageList>
    );
  }

  const aside = (
    <VStack gap={3}>
      <Banner
        status="warning"
        container="section"
        title={t('pi.warning.title')}
        description={t('pi.warning.text')}
      />
      {pi.error ? (
        <Banner
          status="error"
          container="section"
          title={t('pi.error.refresh')}
          description={pi.error}
        />
      ) : null}
      <SessionCard session={pi.session} />
      <ProcessCard projectId={projectId} status={pi.status} />
      <Card padding={3}>
        <VStack gap={2}>
          <Text type="label" weight="semibold">{t('pi.aside.audit')}</Text>
          <ToolAuditList tools={allTools} />
        </VStack>
      </Card>
      {project ? (
        <Card padding={3}>
          <VStack gap={1}>
            <Text size="xsm" color="secondary">{t('nav.projects')}</Text>
            <Text type="code" size="xsm" maxLines={2}>{clip(project.workspace || project.id, 90)}</Text>
          </VStack>
        </Card>
      ) : null}
    </VStack>
  );

  return (
    <Layout
      height="fill"
      header={header}
      content={(
        <LayoutContent padding={0} isScrollable={false}>
          <VStack gap={0} width="100%" height="100%">
            <StackItem size="fill">
              <ChatLayout className="sfo-chat-fill" density="balanced" composer={composer}>
                {log}
              </ChatLayout>
            </StackItem>
          </VStack>
        </LayoutContent>
      )}
      end={isWide ? (
        <LayoutPanel width={340} hasDivider isScrollable padding={3} label={t('pi.aside.session')}>
          {aside}
        </LayoutPanel>
      ) : undefined}
    />
  );
}

export default function PiScreen({ id }: ScreenProps): ReactNode {
  return id ? <PiSessionRoute projectId={id} /> : <PiProjectPicker />;
}

function PiSessionRoute({ projectId }: { projectId: string }): ReactNode {
  const projects = useStore(selProjects);
  const project = projects.find((item) => item.id === projectId) || null;
  if (!project || String(project.status || '') === 'archived') {
    return <PiProjectMissing projectId={projectId} />;
  }
  return <PiSessionLive projectId={projectId} project={project} />;
}
