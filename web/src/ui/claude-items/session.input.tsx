// Claude Code item `session.input` (ADR-308, KONZEPT E-47): a text message the starter of a local session wrote in the
// browser, drawn as Claude Code draws a prompt (`prompt.tsx`).
import type { ChatItem } from '../registries/chat-items';
import { ClaudePrompt } from './prompt';

export const claudeItem: ChatItem = { kind: 'session.input', Component: ClaudePrompt };
