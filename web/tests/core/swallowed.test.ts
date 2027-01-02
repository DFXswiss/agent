// The guard against swallowed refusals (ADR-4749, `swallowed/scan.ts` with what it can and cannot see): a write the hub
// refused is named to the person with its reason and can be tried again. A place that turns such a refusal into nothing
// fails here. Repair it - show the error where the action stands, or run a write that follows an action with `attempt`
// (`core/store/slices/followups.ts`). Only where nobody waits for the write and no page says that it was done is an entry
// of `ALLOWED` right, with the reason. An entry whose place is gone fails as well.
import { execFileSync } from 'node:child_process';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { swallowed } from './swallowed/scan';

/** The places that may drop a refusal, `<path> <function>: <what is written>`, by the reason. */
const ALLOWED: Readonly<Record<string, readonly string[]>> = {
  'the caller is told, and the form keeps the typed note to be saved again (`TimeField`)': [
    'core/work/worklogs.ts logWork: writeNote',
  ],
  'the end of a session: it ends in this browser either way, and its key is deleted here': [
    'core/account/session.ts this.signOut: request',
    'ui/push/start.ts pushSignOut: disablePush',
    'ui/settings/sections/passkeys/AddPasskey.tsx confirm: request',
  ],
  'the session goes on as it is; one that ended asks for a new sign-in': [
    'core/account/session.ts this.renewIfDue: #renew',
  ],
  'the caller gets false and says so; the hub frees the invitation of a given-up registration after 24 hours': [
    'core/account/register.ts abandonRegistration: request',
  ],
  'the caller gets false and says that the passkey stays on the account': [
    'ui/prf-missing/device.ts rejectPasskey: removePasskey',
  ],
  'a request nobody waits for any more, taken back on closing; its code expires': [
    'ui/settings/sections/telegram/TelegramLink.tsx close: cancelLink',
  ],
  'the background work of the community, which the next frame or tick repeats': [
    'core/community/engine.ts this.#frame: follow',
    'core/community/engine.ts this.#frame: refresh',
    'core/community/engine.ts this.#frame: refresh',
    'core/community/engine.ts this.#serve: #call',
    'core/community/engine.ts this.tick: refresh',
  ],
  'the job `github-rewrap` repeats it': ['core/credentials/rotation.ts rotateCredentialKey: rewrapOwnIdentities'],
  'the subscription of this browser, sent again at the next start; the hub drops one that is dead': [
    'core/push/device.ts dropSubscription: deleteByEndpoint',
    'core/push/device.ts resyncPush: deleteByEndpoint',
    'core/push/open.ts onMessage: resyncPush',
    'core/push/open.ts startPush: resyncPush',
  ],
  'the notification stays unread in the list, and the next opening marks it again': [
    'ui/screens/notifications/useOpen.ts useOpen: readNotification',
  ],
};

describe('the web client', () => {
  it('turns no refused write into nothing, but at the places that name why', () => {
    // a program of its own: `client.ts` says why
    const found = execFileSync(process.execPath, [join(import.meta.dirname, 'swallowed/client.ts')], {
      encoding: 'utf8',
    });
    expect(JSON.parse(found)).toEqual(Object.values(ALLOWED).flat().sort());
  });
});

describe('swallowed', () => {
  const SAVE = `export async function save(c) { await c.request('POST', '/v1/x'); }`;
  const of = (text: string, more: Record<string, string> = {}) =>
    swallowed(Object.entries({ 'a.ts': text, 'save.ts': SAVE, ...more }).map(([path, each]) => ({ path, text: each })));

  it.each([
    ['a request with a handler', `const run = (c) => c.request('PUT', '/x').catch(() => null);`, 'request'],
    [
      'the second handler of then',
      `const run = (c) => c.request('DELETE', '/x').then(() => true, () => false);`,
      'request',
    ],
    [
      'a method by a condition',
      `const run = (c, on) => c.request(on ? 'PUT' : 'DELETE', '/x').catch(() => {});`,
      'request',
    ],
    ['an empty catch', `async function run(c) { try { await c.request('PATCH', '/x'); } catch {} }`, 'request'],
    [
      'a catch that answers nothing',
      `async function run(c) { try { await c.request('POST', '/x'); return true; } catch { return false; } }`,
      'request',
    ],
    ['a handler that answers true', `const run = (c) => c.request('PUT', '/x').catch(() => true);`, 'request'],
    [
      'a second handler that answers that it was done',
      `const run = (c) => c.request('PUT', '/x').then(done, () => ({ ok: true, left: [], code: null }));`,
      'request',
    ],
    [
      'a catch that answers true',
      `async function run(c) { try { await c.request('POST', '/x'); } catch { return true; } }`,
      'request',
    ],
    [
      'a catch that answers that it was done',
      `async function run(c) { try { await c.request('POST', '/x'); } catch (e) { return { ok: true, count: -1 } as const; } }`,
      'request',
    ],
    [
      'a catch with a comment alone',
      `async function run(c) { try { await c.request('POST', '/x'); } catch (e) { /* nothing */ } }`,
      'request',
    ],
    [
      'a catch that answers nothing beside one that shows it',
      `async function show() { try { load(); } catch (e) { setCode(e); } }
       async function run(c) { try { await c.request('POST', '/x'); } catch (e) {\n  // nobody waits\n  return; } }`,
      'request',
    ],
    [
      'a handler behind a comment',
      `const run = (c) => c.request('DELETE', '/x'). /* nobody waits */ then(done, () => false);`,
      'request',
    ],
    [
      'a catch with a bracket in a comment',
      `async function run(c) { try { await c.request('POST', '/x'); } catch (e /* ) { show(e) */) { return; } }`,
      'request',
    ],
    [
      'a handler with a letter as an escape',
      String.raw`const run = (c) => c.request('PUT', '/x').c\u0061tch(() => null);`,
      'request',
    ],
    ['a handler on a line of its own', `const run = (c) => c.request('PUT', '/x')\n  .catch(() => null);`, 'request'],
    [
      'functions that call each other',
      `import { save } from './save'; const one = (c, n) => (n ? two(c, n - 1) : null);
       const two = async (c, n) => { await one(c, n); await save(c); }; const run = (c) => one(c, 3).catch(() => null);`,
      'one',
    ],
    ['a handler that answers a word', `const run = (c) => c.request('PUT', '/x').catch(() => 'saved');`, 'request'],
    ['an import', `import { save } from './save'; const run = (c) => save(c).catch(() => undefined);`, 'save'],
    [
      'an import under another name',
      `import { save as put } from './save'; const run = (c) => put(c).catch(() => []);`,
      'put',
    ],
    ['a whole file', `import * as all from './save'; const run = (c) => all.save(c).catch(() => 0);`, 'save'],
    ['a file loaded later', `const run = (c) => import('./save').then((m) => m.save(c)).catch(() => null);`, 'save'],
    [
      'a name of a file loaded later',
      `async function run(c) { const { save } = await import('./save'); await save(c).catch(() => null); }`,
      'save',
    ],
    [
      'a file that exports it again',
      `import { save } from './more'; const run = (c) => save(c).catch(() => null);`,
      'save',
    ],
    [
      'a file that exports all again',
      `import { save } from './all'; const run = (c) => save(c).catch(() => null);`,
      'save',
    ],
    [
      'a file that exports it again under another name',
      `import { put } from './other'; const run = (c) => put(c).catch(() => null);`,
      'put',
    ],
    [
      'a function in between',
      `import { save } from './save'; const twice = async (c) => { await save(c); await save(c); };
       const run = (c) => twice(c).catch(() => null);`,
      'twice',
    ],
    [
      'a callback in between',
      `import { save } from './save'; const twice = useCallback(() => save(c), [c]); const run = () => twice().catch(() => null);`,
      'twice',
    ],
    [
      'a handler that hands the refusal on before',
      `const once = (c) => c.request('POST', '/x').catch((e) => { throw e; }); const run = (c) => once(c).catch(() => null);`,
      'once',
    ],
    [
      'a handler given by its name',
      `const noop = () => {}; const run = (c) => c.request('PUT', '/x').catch(noop);`,
      'request',
    ],
    [
      'a declared handler given by its name',
      `function nothing() { return null; } const run = (c) => c.request('PUT', '/x').then(done, nothing);`,
      'request',
    ],
    [
      'an imported handler',
      `import { noop as ignore } from './noop'; const run = (c) => c.request('PUT', '/x').catch(ignore);`,
      'request',
    ],
    [
      'a handler of a whole file',
      `import * as tools from './noop'; const run = (c) => c.request('PUT', '/x').catch(tools.noop);`,
      'request',
    ],
    [
      'a named handler that hands the refusal on before',
      `const on = (e) => { throw e; }; const once = (c) => c.request('POST', '/x').catch(on);
       const run = (c) => once(c).catch(() => null);`,
      'once',
    ],
  ])('finds %s', (_, text, written) => {
    const more = {
      'more.ts': `export { save } from './save';`,
      'all.ts': `export * from './save';`,
      'other.ts': `export { save as put } from './all';`,
      'noop.ts': `export const noop = () => undefined;`,
    };
    expect(of(text, more)).toEqual([`a.ts run: ${written}`]);
  });

  it('follows a method of the same class', () => {
    const text = `class Box { async #save() { await this.c.request('POST', '/x'); } run() { void this.#save().catch(() => null); } }`;
    expect(of(text)).toEqual(['a.ts this.run: #save']);
  });

  it('finds a method of the same class as the handler', () => {
    const text = `class Box { #ignore() {} run() { void this.c.request('POST', '/x').catch(this.#ignore); } }`;
    expect(of(text)).toEqual(['a.ts this.run: request']);
  });

  it('reads a file whose name holds a `#`, also with a private method', () => {
    const text = `const save = (c) => c.request('POST', '/x'); const run = (c) => save(c).catch(() => null);
      class Box { async #save() { await this.c.request('POST', '/x'); } run() { void this.#save().catch(() => null); } }`;
    expect(swallowed([{ path: 'a#b.ts', text }])).toEqual(['a#b.ts run: save', 'a#b.ts this.run: #save']);
  });

  it.each([
    ['write', `run() { void this.save().catch(() => null); }`, 'save'],
    ['write in a try', `async run() { try { await this.save(); } catch { return null; } }`, 'save'],
    ['handler', `run() { void this.c.request('PUT', '/x').catch(this.ignore); }`, 'request'],
  ])('follows an inherited %s to a base file that is exported again', (_, method, written) => {
    const base = `export class Base { async save() { await this.c.request('POST', '/x'); } ignore() {} }`;
    const text = `export * from './base'; import { Base } from './base'; class Box extends Base { ${method} }`;
    expect(of(text, { 'base.ts': base })).toEqual([`a.ts this.run: ${written}`]);
  });

  it.each([
    ['a read', `const run = (c) => c.request('GET', '/x').catch(() => null);`],
    ['a refusal that is thrown on', `import { save } from './save'; const run = (c) => save(c);`],
    [
      'a handler that takes the error',
      `import { save } from './save'; const run = (c) => save(c).then(() => null, codeOf);`,
    ],
    [
      'a handler given by its name that shows it',
      `const show = (e) => setCode(codeOf(e)); const run = (c) => c.request('PUT', '/x').catch(show);`,
    ],
    [
      'a handler the scan cannot find',
      `import { noop } from 'package'; const run = (c, on) => c.request('PUT', '/x').catch(noop).catch(on.error);`,
    ],
    [
      'a handler that answers with the reason',
      `const run = (c) => c.request('PUT', '/x').catch((e) => ({ ok: false, code: codeOf(e) }));`,
    ],
    [
      'a handler that shows it',
      `import { save } from './save'; const run = (c) => save(c).catch(() => setFailed(true));`,
    ],
    [
      'a catch that shows it',
      `import { save } from './save'; async function run(c) { try { await save(c); } catch (e) { setCode(codeOf(e)); } }`,
    ],
    [
      'a write the person is told of',
      `import { save } from './save'; const told = (c) => attempt(c, step, () => save(c), codeOf);
       const run = (c) => told(c).catch(() => null);`,
    ],
    [
      'a function that handles it itself',
      `import { save } from './save'; const kept = (c) => save(c).catch((e) => show(e)); const run = (c) => kept(c).catch(() => null);`,
    ],
    [
      'a write in a function that is only made there',
      `import { save } from './save'; const make = (c) => { const later = () => save(c); return later; };
       const run = (c) => make(c).catch(() => null);`,
    ],
    [
      'functions that call each other and write nothing',
      `const one = (c) => two(c); const two = (c) => one(c); const run = (c) => one(c).catch(() => null);
       const again = (c) => two(c).catch(() => null);`,
    ],
  ])('leaves out %s', (_, text) => {
    expect(of(text)).toEqual([]);
  });

  it('names every place, also two of one function', () => {
    const text = `import { save } from './save'; async function run(c) { await save(c).catch(() => null); await save(c).catch(() => null); }`;
    expect(of(text)).toEqual(['a.ts run: save', 'a.ts run: save']);
  });
});
