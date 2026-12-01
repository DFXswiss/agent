// The user's personal harness rules (ADR-344, rule E-46): one `personal_rules` credential record of the user
// (`contracts/credentials/personal_rules.json`, body `{text}`), sealed under the user's `CK` with the functions of
// `records.ts`, so the hub stores ciphertext only. Every new session of the user reads them (the runner puts them into
// its harness); the agent tool keeps a copy for the Claude Code sessions of the user's own computer.
//
// - `loadPersonalRules`: the stored rules (`none` without a record; `unverifiable` with the code when the record does
//   not open or its body is not one of the contract – the text is then never shown).
// - `savePersonalRules`: stores the text without trailing white space (`params_invalid` for a text the contract does
//   not allow); `removePersonalRules`: deletes the record (`404` counts as done).
import { isRecord } from '../registry';
import { RequestError, type RequestsContext } from '../requests/client';
import {
  deleteCredential,
  fetchRecord,
  listOwnKeys,
  openCode,
  openRecord,
  type PersonalRulesBody,
  putCredential,
} from './records';

export const RULES_KIND = 'personal_rules' as const;

export type PersonalRules =
  | { readonly status: 'none' }
  | { readonly status: 'stored'; readonly text: string; readonly version: number }
  | { readonly status: 'unverifiable'; readonly code: string; readonly version: number | null };

const headerVersion = (record: unknown): number | null => {
  const header = isRecord(record) && isRecord(record.header) ? record.header : {};
  return Number.isSafeInteger(header.version) ? (header.version as number) : null;
};

/** The stored rules (module comment). */
export async function loadPersonalRules(context: RequestsContext): Promise<PersonalRules> {
  const { userId, identity } = context.store.getState().me;
  if (userId === null || identity === null) throw new RequestError('unauthorized');
  const record = await fetchRecord(context, RULES_KIND);
  if (record === null) return { status: 'none' };
  const keys = (await listOwnKeys(context, userId, identity)).opening;
  try {
    const opened = await openRecord(context, RULES_KIND, record, keys);
    // the checked header has an integer version of at least 1 (`crypto/credential.ts`)
    return {
      status: 'stored',
      text: (opened.body as PersonalRulesBody).text,
      version: opened.header.version as number,
    };
  } catch (error) {
    return { status: 'unverifiable', code: openCode(error), version: headerVersion(record) };
  }
}

/** Stores `text` without trailing white space; the new version. */
export function savePersonalRules(context: RequestsContext, text: string): Promise<number> {
  return putCredential(context, RULES_KIND, { text: text.trimEnd() });
}

/** Deletes the rules (`404` counts as done). */
export function removePersonalRules(context: RequestsContext): Promise<void> {
  return deleteCredential(context, RULES_KIND);
}
