// Parity of the message catalogs per area and of the error catalog, and completeness of the error catalog against
// the closed code lists of contracts/enums/ (06-web.md section 2.5, ADR-027 section 4); and that the texts treat the
// subscriptions of both providers the same.
import { readdirSync, readFileSync } from 'node:fs';
import { basename, join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { defaultMaxMs } from '../../e2e/volume/maximum.ts';
import { LOCALES } from '../../src/core/i18n';
import { WEB_DIR } from '../helpers';

const I18N_DIR = join(WEB_DIR, 'src/core/i18n');
const CATALOG_DIR = join(I18N_DIR, 'catalog');
const ENUMS_DIR = join(WEB_DIR, '../contracts/enums');

const readJson = (path: string): Record<string, unknown> => JSON.parse(readFileSync(path, 'utf8'));

const areas = [...new Set(readdirSync(CATALOG_DIR).map((name) => name.split('.')[0]!))].sort();

describe('area catalogs', () => {
  it('exist', () => {
    expect(areas).toEqual(expect.arrayContaining(['app', 'notfound']));
  });

  it.each(areas)('%s has one file per locale with the same keys and non-empty texts', (area) => {
    const files = readdirSync(CATALOG_DIR).filter((name) => name.startsWith(`${area}.`));
    expect(files.sort()).toEqual(LOCALES.map((locale) => `${area}.${locale}.json`).sort());
    const [first, ...rest] = LOCALES.map((locale) => readJson(join(CATALOG_DIR, `${area}.${locale}.json`)));
    for (const other of rest) expect(Object.keys(other).sort()).toEqual(Object.keys(first!).sort());
    for (const catalog of [first!, ...rest]) {
      for (const text of Object.values(catalog)) expect(typeof text === 'string' && text.trim() !== '').toBe(true);
    }
  });
});

describe('lazily added area catalogs', () => {
  const LAZY_DIR = join(I18N_DIR, 'lazy');
  const lazy = [
    ...new Set(
      readdirSync(LAZY_DIR)
        .filter((name) => name.endsWith('.json'))
        .map((name) => name.split('.')[0]!),
    ),
  ];

  it.each(lazy)(
    '%s has one file per locale with the same keys, a module that adds it, and no eager twin',
    async (area) => {
      const [first, ...rest] = LOCALES.map((locale) => readJson(join(LAZY_DIR, `${area}.${locale}.json`)));
      for (const other of rest) expect(Object.keys(other).sort()).toEqual(Object.keys(first!).sort());
      for (const catalog of [first!, ...rest]) {
        for (const text of Object.values(catalog)) expect(typeof text === 'string' && text.trim() !== '').toBe(true);
      }
      expect(areas).not.toContain(area);
      await import(`../../src/core/i18n/lazy/${area}.ts`);
      const { catalogs } = await import('../../src/core/i18n');
      for (const [index, locale] of LOCALES.entries()) {
        const texts = [first!, ...rest][index]!;
        for (const [key, text] of Object.entries(texts)) expect(catalogs[locale][`${area}.${key}`]).toBe(text);
      }
    },
  );
});

/** Every text of the translation files of `locale` by its full key; a text of the error catalog as
 *  `errors.<code>.<part>`. */
function textsOf(locale: string): [string, string][] {
  const files = [CATALOG_DIR, join(I18N_DIR, 'lazy')].flatMap((dir) =>
    readdirSync(dir)
      .filter((name) => name.endsWith(`.${locale}.json`))
      .map((name) => join(dir, name)),
  );
  const areaTexts = files.flatMap((path) =>
    Object.entries(readJson(path)).map(([key, text]): [string, string] => [
      `${basename(path, `.${locale}.json`)}.${key}`,
      String(text),
    ]),
  );
  const errorTexts = Object.entries(readJson(join(I18N_DIR, `errors.${locale}.json`))).flatMap(([code, parts]) =>
    Object.entries(parts as object).map(([part, text]): [string, string] => [`errors.${code}.${part}`, String(text)]),
  );
  return [...areaTexts, ...errorTexts];
}

// the owner order of 2026-12-27: the subscriptions of both providers are treated the same, each named by its provider
describe('the subscriptions of both providers in the texts', () => {
  const SECOND = /second (agent )?program|program record|zweite\w* (agent\w*-?)?programm|programm-?(datens|eintr)/i;
  const SUBSCRIPTION = /subscription|\bAbos?\b/i;
  const CLAUDE = /\bClaude\b|\bAnthropic\b/;
  const CHATGPT = /\bChatGPT\b|\bOpenAI\b|\bCodex\b/;
  /** The texts about a subscription that name one provider only, because they are about exactly that one. */
  const ONE_PROVIDER = [
    // the name of a stored record, and the heading of exactly that provider's login
    'credentials-shell.kind.claude_subscription',
    'credentials-shell.kind.openai_subscription',
    'credentials.claude.title',
    'credentials.program-subscription.title',
    'credentials.model.openai.subscription',
    // why the token of a local Claude Code login cannot be renewed, shown for a record with that origin only
    'credentials.list.renew.why.login_token',
    // which access serves a model of the family
    'claude.binding.claude',
    'claude.binding.openai',
    // the quota a paused task waits for: the figure of the subscriptions of exactly that provider
    'model.urgency.quota.general',
    'model.urgency.quota.openai',
  ].sort();

  it.each(LOCALES)('%s calls none of them the second program or a program record', (locale) => {
    expect(textsOf(locale).filter(([, text]) => SECOND.test(text))).toEqual([]);
    for (const wrong of [
      'your own login of the second agent program',
      'the second program',
      'a program record',
      'dein Login des zweiten Agent-Programms',
      'das zweite Programm',
      'der Programm-Datensatz',
    ])
      expect(wrong).toMatch(SECOND);
  });

  it.each(LOCALES)('%s names one provider only where a text is about that one', (locale) => {
    const found = textsOf(locale)
      .filter(([, text]) => SUBSCRIPTION.test(text) && CLAUDE.test(text) !== CHATGPT.test(text))
      .map(([key]) => key);
    // exactly the listed ones: a new text has to be decided, and a changed one leaves the list
    expect(found.sort()).toEqual(ONE_PROVIDER);
  });

  /** The texts shown for either provider without naming one: the failures the logins and the sessions of both report,
   *  the start of a session and the access preference. */
  const NEUTRAL = [
    /^errors\.(agent_exited|agent_start_failed|login_automation_failed|subscription_duplicate_account)\./,
    /^guest-error\.subagent_hook_seen$/,
    /^hosted\.(session\.agent_starting|terminal)(\.unknown)?$/,
    /^model\.access\.(subscription|api_key)$/,
  ];

  it.each(LOCALES)('%s names no provider in the texts shown for both', (locale) => {
    const texts = textsOf(locale).filter(([key]) => NEUTRAL.some((shown) => shown.test(key)));
    expect(texts).toHaveLength(4 * 3 + 1 + 4 + 2);
    expect(texts.filter(([, text]) => CLAUDE.test(text) || CHATGPT.test(text))).toEqual([]);
  });
});

describe('the German texts of the subscriptions', () => {
  // "ss" as in Switzerland; older texts of other areas still have the other letter, so this reads its own area alone
  it('have no \u00df', () => {
    const texts = textsOf('de').filter(([key]) => /^subscription(s|-login)\./.test(key));
    expect(texts.length).toBeGreaterThan(200);
    expect(texts.filter(([, text]) => text.includes('\u00df')).map(([key]) => key)).toEqual([]);
  });
});

// the hub takes a measured value as the reason of an ignored test run only above this maximum (`over_maximum`)
describe('the texts of an ignored test run', () => {
  const maximum = defaultMaxMs(readFileSync(join(WEB_DIR, '../scripts/list_entries.py'), 'utf8'));

  it.each(LOCALES)('%s name the default maximum of its one place', (locale) => {
    const texts = new Map(textsOf(locale));
    for (const key of ['merge.tree.found.ignore_unnamed', 'repos.rules.intro']) {
      expect(texts.get(key)?.match(/\d+ ms/g)).toEqual([`${maximum} ms`]);
    }
  });
});

describe('error catalog', () => {
  const catalogs = LOCALES.map((locale) => readJson(join(I18N_DIR, `errors.${locale}.json`)));

  it('has the same codes in every locale with title, body and action', () => {
    for (const catalog of catalogs) {
      expect(Object.keys(catalog)).toEqual(Object.keys(catalogs[0]!));
      for (const entry of Object.values(catalog)) {
        expect(Object.keys(entry as object)).toEqual(['title', 'body', 'action']);
      }
    }
  });

  it('has an entry for every code of contracts/enums', () => {
    const enums = (name: string) => readJson(join(ENUMS_DIR, name));
    const codes = new Set<string>([
      ...(enums('error-codes.json').codes as { code: string }[]).map((entry) => entry.code),
      ...(enums('operation-error-codes.json').codes as string[]),
      ...(enums('session-failure-reasons.json').reasons as string[]),
      ...(enums('task-states.json').scheduling_reasons as string[]),
    ]);
    expect(codes.size).toBeGreaterThan(100);
    for (const catalog of catalogs) expect(Object.keys(catalog).sort()).toEqual([...codes].sort());
  });
});
