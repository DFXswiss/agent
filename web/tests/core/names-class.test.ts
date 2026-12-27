// Rule E-19 for names (ADR-073): the interface never names a person, a device, a workgroup, an organization or a
// task by a technical ID. Two permanent checks keep the class out: no message of the catalogs carries an ID (`{id}`)
// or an ID fragment ("…{x}"), except the explicit "ID: …" line shown on request and the listed technical messages;
// and no source file under `src/ui` cuts an ID for display (`<something>Id.slice(…)`), except the listed technical
// ones. A new view that needs a fallback uses `ui/names/names.tsx` (a sentence, the ID on request).
import { readdirSync, readFileSync, statSync } from 'node:fs';
import { join, relative } from 'node:path';
import { describe, expect, it } from 'vitest';
import { WEB_DIR } from '../helpers';

const CATALOG_DIR = join(WEB_DIR, 'src/core/i18n/catalog');
const LAZY_DIR = join(WEB_DIR, 'src/core/i18n/lazy');
const UI_DIR = join(WEB_DIR, 'src/ui');

/** Messages that may carry an ID, with the reason. */
const ID_MESSAGES: Readonly<Record<string, string>> = {
  'names.id.value': 'the ID shown on request, beside the name or the sentence',
  'operations.duplicate-of': 'an operation is technical and has no name; the ID is what the user compares',
  'telegram-bot.bot.id':
    "the Telegram bot's own numeric ID, which @BotFather and the token show: no ID of the platform; its username, " +
    'when known, is shown beside it (ADR-706)',
  'calm.copy-id.full':
    "the copy control of the design's short ID (`calm/ShortId.tsx`) names the whole ID it copies for a screen " +
    'reader: the ID is the thing shown there, never a stand-in for a name',
  'telegram-bot.accounts.item':
    'a linked Telegram account is known by its numeric Telegram user ID only: the record keeps no Telegram name ' +
    '(ADR-706 §2), and the user compares it with the ID the agent tool lists',
  ...Object.fromEntries(
    [
      'admins',
      'owner',
      'admins_login',
      'owner_login',
      'outside',
      'absent',
      'unopened',
      'none',
      'unverifiable',
      'unloaded',
      'program',
      'file',
      'gone',
    ].map((reason) => [
      `subscriptions.address.missing.${reason}`,
      'a subscription whose address is not known has no name: its title is the sentence why, and the ID beside ' +
        'the sentence tells several such rows apart (a known address is the title instead; the justified deviation ' +
        'from C4 and C9 of ADR-1892 section 6c as amended on 2026-12-23)',
    ]),
  ),
  ...Object.fromEntries(
    ['installation.app', 'installation.unknown', 'app.unknown', 'account.unknown', 'key'].map((name) => [
      `subscriptions.github.name.${name}`,
      'a line of the GitHub quota whose name the hub does not know, or a token, which has none: its kind and the ' +
        'number GitHub gives it (of a token the start of its fingerprint) tell the lines apart; no ID of the platform',
    ]),
  ),
};

/** Source lines under `src/ui` that may cut an ID, with the reason. */
const ID_CUTS: Readonly<Record<string, string>> = {
  'calm/ShortId.tsx: label={id.slice(0, SHORT_ID)}':
    "the design's short ID (06-web.md section 12.3a, the prototype's PROTO.id): where a page shows an ID itself, its " +
    'first eight characters in the monospace with the whole ID as tooltip and copy; a thing with a name keeps its ' +
    'name (`NameWithId`)',
  'calm/ShortId.tsx: /\\w/.test(id.charAt(SHORT_ID)) ? `${id.slice(0, SHORT_ID)} ${id.slice(SHORT_ID)}` : id;':
    "the spoken name of the short ID's copy control: the whole ID, only parted after the shown characters so they stay " +
    'a word of their own (WCAG 2.5.3); nothing is cut away',
  'shell/AccountMenu.tsx: @{person.userId.slice(0, SHORT_ID)}':
    "the account menu shows the person's own short ID below their own name, as the prototype's account menu; the " +
    'name is there, the ID never stands in for it',
  "subscriptions/GitHubQuotaChart.tsx: return t('subscriptions.github.name.key', { id: id.slice(0, 6) });":
    'an access token of GitHub has no name; the start of its fingerprint tells two tokens of the quota chart apart',
  'task-tabs/charges/ChargesTab.tsx: session: row.sessionId.slice(0, 8),':
    'a session is no person, device, workgroup or organization and has no name; the charges table tells them apart',
  'task-tabs/consumption/ConsumptionTab.tsx: session: vm.sessionId.slice(0, 8),':
    'a session has no name; the breakdown of the consumption tells the session of a work VM apart (ADR-477)',
  'task-tabs/consumption/ConsumptionTab.tsx: session: row.sessionId.slice(0, 8),':
    'a session has no name; the breakdown of the consumption tells its sessions apart (ADR-477)',
};

const ID_CUT = /[A-Za-z_.]*(?:[iI]d|_id|ID)[!?]?\)?\.slice\(/;

function files(dir: string): string[] {
  return readdirSync(dir).flatMap((name) => {
    const path = join(dir, name);
    return statSync(path).isDirectory() ? files(path) : /\.tsx?$/.test(name) ? [path] : [];
  });
}

describe('no technical ID instead of a name', () => {
  it('no catalog message shows an ID or an ID fragment', () => {
    const found: string[] = [];
    const files = [CATALOG_DIR, LAZY_DIR].flatMap((dir) =>
      readdirSync(dir)
        .filter((name) => name.endsWith('.json'))
        .map((name) => [dir, name] as const),
    );
    for (const [dir, name] of files) {
      const area = name.split('.')[0]!;
      const catalog = JSON.parse(readFileSync(join(dir, name), 'utf8')) as Record<string, string>;
      for (const [key, text] of Object.entries(catalog)) {
        const id = `${area}.${key}`;
        if ((/\{id\}/.test(text) || /…\{/.test(text)) && !(id in ID_MESSAGES)) found.push(`${name}: ${key}`);
      }
    }
    expect(found).toEqual([]);
  });

  it('no screen cuts an ID for display', () => {
    const found: string[] = [];
    for (const path of files(UI_DIR)) {
      for (const line of readFileSync(path, 'utf8').split('\n')) {
        const entry = `${relative(UI_DIR, path)}: ${line.trim()}`;
        if (ID_CUT.test(line) && !(entry in ID_CUTS)) found.push(entry);
      }
    }
    expect(found).toEqual([]);
  });

  it('the allowed exceptions still exist (a stale entry is removed)', () => {
    const lines = new Set(
      files(UI_DIR).flatMap((path) =>
        readFileSync(path, 'utf8')
          .split('\n')
          .map((line) => `${relative(UI_DIR, path)}: ${line.trim()}`),
      ),
    );
    for (const entry of Object.keys(ID_CUTS)) expect(lines.has(entry)).toBe(true);
    const keys = new Set(
      [CATALOG_DIR, LAZY_DIR].flatMap((dir) =>
        readdirSync(dir)
          .filter((name) => name.endsWith('.json'))
          .flatMap((name) =>
            Object.keys(JSON.parse(readFileSync(join(dir, name), 'utf8'))).map((k) => `${name.split('.')[0]}.${k}`),
          ),
      ),
    );
    for (const id of Object.keys(ID_MESSAGES)) expect(keys.has(id)).toBe(true);
  });

  it('finds what it is meant to find', () => {
    expect(ID_CUT.test("t('x', { id: row.id.slice(-6) })")).toBe(true);
    expect(ID_CUT.test('principal_id!.slice(0, 8)')).toBe(true);
    expect(ID_CUT.test('text.slice(0, 8)')).toBe(false);
  });
});
