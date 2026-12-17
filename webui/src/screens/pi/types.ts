/**
 * types.ts — normalise pi's thread and live events into view models.
 *
 * pi sends `AgentMessage` objects (`user` / `assistant` / `toolResult` / …) with
 * content blocks (`text` / `thinking` / `toolCall`).  The UI wants one flat
 * message with text + thinking + tool cards, and a live draft folded from
 * `pi.*` events.  Everything here is pure so the hook stays testable.
 */

export type PiToolState = 'running' | 'complete' | 'error';

export interface PiToolCall {
  id: string;
  name: string;
  args?: unknown;
  state: PiToolState;
  output?: string;
  partial?: string;
  durationMs?: number;
}

export interface PiMessage {
  id: string;
  role: 'user' | 'assistant' | 'system' | 'other';
  text: string;
  thinking: string;
  ts: number;
  tools: PiToolCall[];
}

export interface PiDraft {
  text: string;
  thinking: string;
  tools: PiToolCall[];
  notice: string;
}

export interface PiUiRequest {
  requestId: string;
  method: string;
  title?: string;
  message?: string;
  options?: string[];
  placeholder?: string;
  timeout?: number;
}

export interface PiModelOption {
  provider: string;
  id: string;
  name: string;
}

export interface PiProcessRow {
  project_id: string;
  pid: number | null;
  alive: boolean;
  idle_s: number;
  exit_code: number | null;
  stderr_tail: string[];
}

export interface PiStatus {
  enabled: boolean;
  available: boolean;
  command: string[];
  max_processes: number;
  processes: PiProcessRow[];
}

export function emptyDraft(): PiDraft {
  return { text: '', thinking: '', tools: [], notice: '' };
}

type Block = Record<string, unknown>;

function blocksOf(content: unknown): Block[] {
  if (typeof content === 'string') return [{ type: 'text', text: content }];
  if (!Array.isArray(content)) return [];
  return content.filter((block): block is Block => Boolean(block) && typeof block === 'object');
}

function joinText(blocks: Block[], type: 'text' | 'thinking'): string {
  return blocks
    .filter((block) => block.type === type)
    .map((block) => String(type === 'text' ? block.text ?? '' : block.thinking ?? ''))
    .filter(Boolean)
    .join('\n')
    .trim();
}

/** Fold `toolResult` messages into the assistant tool calls they answered. */
export function normalizeMessages(raw: unknown): PiMessage[] {
  const list = Array.isArray(raw)
    ? raw.filter((item): item is Record<string, unknown> => Boolean(item) && typeof item === 'object')
    : [];
  const results = new Map<string, { text: string; isError: boolean }>();
  for (const message of list) {
    if (String(message.role || '') !== 'toolResult') continue;
    const id = String(message.toolCallId || '');
    if (!id) continue;
    results.set(id, {
      text: joinText(blocksOf(message.content), 'text'),
      isError: Boolean(message.isError),
    });
  }

  const out: PiMessage[] = [];
  list.forEach((message, index) => {
    const role = String(message.role || 'other');
    if (role === 'toolResult') return; // rendered inside the assistant message
    const blocks = blocksOf(message.content);
    const toolCalls: PiToolCall[] = role === 'assistant'
      ? blocks.filter((block) => block.type === 'toolCall').map((block) => {
        const id = String(block.id ?? '');
        const result = results.get(id);
        return {
          id,
          name: String(block.name ?? 'tool'),
          args: block.arguments,
          state: result ? (result.isError ? 'error' : 'complete') : 'complete',
          output: result?.text,
        } satisfies PiToolCall;
      })
      : [];

    let text = joinText(blocks, 'text');
    if (role === 'bashExecution') {
      text = [`$ ${String(message.command ?? '')}`, String(message.output ?? '')].join('\n').trim();
    } else if ((role === 'compactionSummary' || role === 'branchSummary') && !text) {
      text = joinText(blocks, 'text');
    }

    const viewRole: PiMessage['role'] = role === 'user' || role === 'assistant' || role === 'system'
      ? role
      : 'other';
    out.push({
      id: String(message.id ?? `m-${index}-${String(message.timestamp ?? '')}`),
      role: viewRole,
      text,
      thinking: joinText(blocks, 'thinking'),
      ts: Number(message.timestamp) || Date.now(),
      tools: toolCalls,
    });
  });
  return out;
}

function upsertTool(tools: PiToolCall[], next: PiToolCall): PiToolCall[] {
  const index = tools.findIndex((tool) => tool.id === next.id);
  if (index < 0) return [...tools, next];
  const copy = [...tools];
  copy[index] = { ...copy[index], ...next };
  return copy;
}

/** Apply one `pi.*` event to the live draft (pure). */
export function foldEvent(draft: PiDraft, event: { type: string; data?: Record<string, unknown> }): PiDraft {
  const data = (event.data || {}) as Record<string, unknown>;
  switch (event.type) {
    case 'pi.delta':
      return { ...draft, text: draft.text + String(data.text ?? '') };
    case 'pi.thinking.delta':
      return { ...draft, thinking: draft.thinking + String(data.text ?? '') };
    case 'pi.tool.start':
      return {
        ...draft,
        tools: upsertTool(draft.tools, {
          id: String(data.tool_call_id ?? ''),
          name: String(data.tool_name ?? 'tool'),
          args: data.args,
          state: 'running',
        }),
      };
    case 'pi.tool.delta': {
      const id = String(data.tool_call_id ?? '');
      if (!draft.tools.some((tool) => tool.id === id)) return draft;
      return { ...draft, tools: upsertTool(draft.tools, { id, name: '', state: 'running', partial: formatPartial(data.partial) }) };
    }
    case 'pi.tool.end': {
      const id = String(data.tool_call_id ?? '');
      return {
        ...draft,
        tools: upsertTool(draft.tools, {
          id,
          name: String(data.tool_name ?? 'tool'),
          state: data.is_error ? 'error' : 'complete',
          output: String(data.output ?? ''),
          durationMs: typeof data.duration_ms === 'number' ? data.duration_ms : undefined,
        }),
      };
    }
    case 'pi.compaction.start':
      return { ...draft, notice: 'compaction' };
    case 'pi.compaction.end':
      return { ...draft, notice: '' };
    default:
      return draft;
  }
}

function formatPartial(value: unknown): string {
  if (value == null) return '';
  if (typeof value === 'string') return value;
  try {
    return JSON.stringify(value).slice(0, 2000);
  } catch {
    return String(value);
  }
}

export function uiRequestOf(event: { type: string; data?: Record<string, unknown> }): PiUiRequest | null {
  if (event.type !== 'pi.ui.request') return null;
  const data = event.data || {};
  const requestId = String(data.request_id ?? '');
  if (!requestId) return null;
  return {
    requestId,
    method: String(data.method ?? 'confirm'),
    title: data.title ? String(data.title) : undefined,
    message: data.message ? String(data.message) : undefined,
    options: Array.isArray(data.options) ? data.options.map((option) => String(option)) : undefined,
    placeholder: data.placeholder ? String(data.placeholder) : undefined,
    timeout: typeof data.timeout === 'number' ? data.timeout : undefined,
  };
}

export function normalizeModels(raw: unknown): PiModelOption[] {
  const list = Array.isArray(raw) ? raw : [];
  return list
    .map((item) => {
      const model = (item || {}) as Record<string, unknown>;
      return {
        provider: String(model.provider ?? ''),
        id: String(model.id ?? model.modelId ?? ''),
        name: String(model.name ?? model.id ?? ''),
      };
    })
    .filter((model) => model.id.length > 0);
}

/** One-line target text for `ChatToolCalls`. */
export function toolTarget(tool: PiToolCall): string {
  if (tool.args == null) return tool.partial ? tool.partial.slice(0, 120) : '';
  if (typeof tool.args === 'string') return tool.args.slice(0, 120);
  try {
    return JSON.stringify(tool.args).slice(0, 120);
  } catch {
    return '';
  }
}

/** Full, human-readable tool arguments for the audit/detail views. */
export function toolArgs(tool: PiToolCall): string {
  if (tool.args == null) return '';
  if (typeof tool.args === 'string') return tool.args;
  try {
    return JSON.stringify(tool.args, null, 2);
  } catch {
    return String(tool.args);
  }
}

export function toolOutput(tool: PiToolCall): string {
  return tool.output || tool.partial || '';
}
