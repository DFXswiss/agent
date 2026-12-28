// Chat timeline items discovered at `src/ui/chat-items/<kind>.tsx` (export `chatItem`, ADR-027 §4): one renderer
// per item kind (e.g. `prompt`, `session.output`); the file name is the kind. The tab "Claude Code" draws the same
// items the way Claude Code draws a conversation, with its own renderers at `src/ui/claude-items/<kind>.tsx` (export
// `claudeItem`, ADR-105 addendum of 2026-12-02).
import type { ComponentType } from 'react';
import { baseName, collect, hasShape, type ModuleMap } from '../../core/registry';

export interface ChatItemProps {
  /** The verified, decrypted timeline item; each renderer narrows it to its kind. */
  readonly item: unknown;
}

export interface ChatItem {
  readonly kind: string;
  readonly Component: ComponentType<ChatItemProps>;
  /** The item can show a chart (the memory timeline of a run): its row is never indented, also a subagent's, so the
   *  chart has the chat column's full width (ADR-3757: no horizontal margin between a chart and the page's content
   *  column, no padding of a plain wrapper); the label "Subagent 1.2" still names the subagent. */
  readonly charts?: true;
}

const itemModules: ModuleMap = import.meta.glob('../chat-items/*.tsx', { eager: true });
const claudeModules: ModuleMap = import.meta.glob('../claude-items/*.tsx', { eager: true });

const isItem = (value: unknown): value is ChatItem => hasShape(value, { kind: 'string', Component: 'component' });

export function chatItems(modules: ModuleMap = itemModules, name = 'chatItem'): ReadonlyMap<string, ChatItem> {
  const items = new Map<string, ChatItem>();
  for (const { path, value } of collect(modules, name, isItem)) {
    if (value.kind !== baseName(path, '.tsx')) throw new Error(`${path}: kind "${value.kind}" must match the file`);
    items.set(value.kind, value);
  }
  return items;
}

/** The renderers of the tab "Claude Code" (module comment). */
export const claudeItems = (modules: ModuleMap = claudeModules): ReadonlyMap<string, ChatItem> =>
  chatItems(modules, 'claudeItem');
