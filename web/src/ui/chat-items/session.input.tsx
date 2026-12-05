// Chat item `session.input` (ADR-308, KONZEPT E-47): a text message the starter of a local session wrote in the
// browser, shown like a prompt (author, time, plain text). The local session is removed (ADR-484): the hub takes no new
// ones, and the stored ones of ended local sessions stay readable here.
import type { ChatItem } from '../registries/chat-items';
import { Prompt } from './prompt';

export const chatItem: ChatItem = { kind: 'session.input', Component: Prompt };
