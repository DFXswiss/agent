// Chat item `session.input` (ADR-308, KONZEPT E-47): a text message the starter of a local session wrote in the
// browser, shown like a prompt (author, time, plain text); the runner of the starter's Mac wrote it into the session.
import type { ChatItem } from '../registries/chat-items';
import { Prompt } from './prompt';

export const chatItem: ChatItem = { kind: 'session.input', Component: Prompt };
