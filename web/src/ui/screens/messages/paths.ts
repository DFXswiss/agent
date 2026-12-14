// The addresses of the direct messages (ADR-1050): a module of its own, so a screen that links to a conversation (the
// member list) does not load the screens of the messages. `conversationPath` is a link helper of the one-place check
// (web/tests/ui/one-place.test.tsx); no quote inside its template, so the check reads the path.

/** The path of the landing page of the messages of `org`. */
export function messagesPath(org: string): string {
  return `/o/${encodeURIComponent(org)}/messages`;
}

/** The path of the conversation with `other` in `org`. */
export function conversationPath(org: string, other: string): string {
  return `/o/${encodeURIComponent(org)}/messages/${encodeURIComponent(other)}`;
}
