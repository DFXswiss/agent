// Request and response bodies of the four device-request kinds against contracts/requests/ (closed key sets, formats).
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { WEB_DIR } from '../../helpers';
import {
  checkResponseBody,
  FAILURE_CODES,
  isGithubBody,
  isRequestKind,
  PROGRESS_STAGES,
  REQUEST_KINDS,
  SIGNING_OUTCOMES,
  SOURCES,
  validRequestBody,
} from '../../../src/core/requests/bodies';

const contract = (name: string) =>
  JSON.parse(readFileSync(join(WEB_DIR, '..', 'contracts', 'requests', name), 'utf8')) as Record<string, unknown>;

describe('closed lists', () => {
  it('match the contracts', () => {
    const objects = contract('objects.json') as { $defs: { failure_code: { enum: string[] } } };
    expect([...FAILURE_CODES]).toEqual(objects.$defs.failure_code.enum);
    const login = contract('claude.login.response.json') as { oneOf: { properties: { stage?: { enum: string[] } } }[] };
    expect([...PROGRESS_STAGES]).toEqual(login.oneOf[1]!.properties.stage!.enum);
    const common = JSON.parse(readFileSync(join(WEB_DIR, '..', 'contracts', 'common.json'), 'utf8'));
    expect([...REQUEST_KINDS]).toEqual(common.$defs.request_kind.enum);
    expect(isRequestKind('github.connect')).toBe(true);
    expect(isRequestKind('github.disconnect')).toBe(false);
  });
});

describe('validRequestBody', () => {
  it('accepts exactly the bodies of each kind', () => {
    expect(validRequestBody('github.connect', {}, false)).toBe(true);
    expect(validRequestBody('github.connect', {}, true)).toBe(false);
    expect(validRequestBody('github.connect', { a: 1 }, false)).toBe(false);
    expect(validRequestBody('github.connect', { token: 'ghp_x' }, false)).toBe(true);
    expect(validRequestBody('github.connect', { release_wg: '0190f000-0000-7000-8000-0000000000e1' }, false)).toBe(
      true,
    );
    expect(validRequestBody('github.connect', { release_wg: 'default' }, false)).toBe(false);
    expect(validRequestBody('github.connect', { token: 'ghp_x' }, true)).toBe(false);
    expect(validRequestBody('github.connect', { token: '' }, false)).toBe(false);
    expect(validRequestBody('github.connect', { token: 'a b' }, false)).toBe(false);
    expect(validRequestBody('github.connect', { token: 5 }, false)).toBe(false);
    expect(validRequestBody('github.connect', { token: 'x'.repeat(4097) }, false)).toBe(false);
    // the device flow of a named app (KOR-65), never together with a token
    expect(validRequestBody('github.connect', { app: 'oauth_app' }, false)).toBe(true);
    expect(validRequestBody('github.connect', { app: 'github_app' }, false)).toBe(true);
    expect(validRequestBody('github.connect', { app: 'gitlab' }, false)).toBe(false);
    expect(validRequestBody('github.connect', { app: 'oauth_app', token: 'ghp_x' }, false)).toBe(false);
    expect(validRequestBody('github.connect', { token: 'x', extra: 1 }, false)).toBe(false);
    expect(validRequestBody('mailbox.check', {}, false)).toBe(true);
    for (const kind of ['anthropic_api_key', 'claude_subscription', 'openai_subscription']) {
      expect(validRequestBody('credential.check', { kind }, false)).toBe(true);
      expect(validRequestBody('credential.check', { kind }, true)).toBe(false);
      expect(validRequestBody('credential.check', { kind, extra: 1 }, false)).toBe(false);
    }
    // the account a person's GitHub token belongs to (ADR-3819)
    expect(validRequestBody('credential.check', { kind: 'github' }, false)).toBe(true);
    expect(validRequestBody('credential.check', { kind: 'github' }, true)).toBe(false);
    expect(validRequestBody('credential.check', { kind: 'gitlab' }, false)).toBe(false);
    expect(validRequestBody('claude.login', { mode: 'manual' }, false)).toBe(true);
    expect(validRequestBody('claude.login', { mode: 'manual', email: 'claude@example.com' }, false)).toBe(true);
    expect(validRequestBody('claude.login', { mode: 'manual', email: 'claude' }, false)).toBe(false);
    expect(validRequestBody('claude.login', { mode: 'automatic' }, false)).toBe(true);
    expect(validRequestBody('claude.login', { mode: 'other' }, false)).toBe(false);
    expect(validRequestBody('claude.login', { code: 'abc-123' }, true)).toBe(true);
    expect(validRequestBody('claude.login', { code: 'a b' }, true)).toBe(false);
    expect(validRequestBody('claude.login', { code: 'x'.repeat(513) }, true)).toBe(false);
    expect(validRequestBody('claude.login', { code: 'x', extra: 1 }, true)).toBe(false);
    expect(validRequestBody('claude.login', null, false)).toBe(false);
  });
});

describe('checkResponseBody', () => {
  const code = {
    step: 'device_code',
    user_code: 'ABCD-1234',
    verification_uri: 'https://github.com/login/device',
    expires_in: 900,
  };

  it('accepts the steps of github.connect', () => {
    expect(checkResponseBody('github.connect', code)).toEqual(code);
    expect(
      checkResponseBody('github.connect', { ...code, verification_uri: 'http://127.0.0.1:8080/device' }),
    ).not.toBeNull();
    expect(checkResponseBody('github.connect', { step: 'done', login: 'octo-cat' })).not.toBeNull();
    expect(
      checkResponseBody('github.connect', { step: 'done', login: 'octo-cat', scopes: ['repo'], source: 'token' }),
    ).not.toBeNull();
    expect(checkResponseBody('github.connect', { step: 'done', login: 'o', scopes: [] })).not.toBeNull();
    expect(checkResponseBody('github.connect', { step: 'failed', code: 'sso_required' })).not.toBeNull();
    expect(checkResponseBody('github.connect', { step: 'failed', code: 'timeout' })).not.toBeNull();
  });

  it('refuses malformed github.connect steps', () => {
    for (const bad of [
      { ...code, user_code: 'abcd' },
      { ...code, verification_uri: 'http://github.com/login/device' },
      { ...code, verification_uri: `https://${'a'.repeat(2050)}` },
      { ...code, expires_in: 0 },
      { ...code, expires_in: 3601 },
      { ...code, expires_in: 1.5 },
      { ...code, extra: true },
      { step: 'done', login: 'bad login' },
      { step: 'done' },
      { step: 'done', login: 'o', scopes: 'repo' },
      { step: 'done', login: 'o', scopes: ['Repo Write'] },
      { step: 'done', login: 'o', scopes: Array.from({ length: 65 }, () => 'repo') },
      { step: 'done', login: 'o', source: 'paste' },
      { step: 'failed', code: 'other' },
      { step: 'failed', code: 'timeout', more: 1 },
      { step: 'authorize', url: 'https://example.com' },
      'done',
    ]) {
      expect(checkResponseBody('github.connect', bad)).toBeNull();
    }
  });

  it('accepts and refuses the steps of claude.login', () => {
    expect(checkResponseBody('claude.login', { step: 'authorize', url: 'https://claude.ai/x' })).not.toBeNull();
    expect(
      checkResponseBody('claude.login', { step: 'authorize', url: 'https://claude.ai/x', automation: 'failed' }),
    ).not.toBeNull();
    expect(
      checkResponseBody('claude.login', { step: 'authorize', url: 'https://claude.ai/x', automation: 'ok' }),
    ).toBeNull();
    expect(checkResponseBody('claude.login', { step: 'authorize', url: 'ftp://x' })).toBeNull();
    expect(checkResponseBody('claude.login', { step: 'progress', stage: 'email_entered' })).not.toBeNull();
    expect(checkResponseBody('claude.login', { step: 'progress', stage: 'other' })).toBeNull();
    expect(checkResponseBody('claude.login', { step: 'done' })).not.toBeNull();
    expect(checkResponseBody('claude.login', { step: 'done', email: 'ada@example.com' })).not.toBeNull();
    expect(checkResponseBody('claude.login', { step: 'done', email: 'no-at' })).toBeNull();
    expect(checkResponseBody('claude.login', { step: 'device_code' })).toBeNull();
  });

  it('accepts and refuses the steps of the checks', () => {
    for (const kind of ['credential.check', 'mailbox.check'] as const) {
      expect(checkResponseBody(kind, { step: 'done', valid: false })).not.toBeNull();
      expect(checkResponseBody(kind, { step: 'done', valid: 'yes' })).toBeNull();
      expect(checkResponseBody(kind, { step: 'progress', stage: 'authorized' })).toBeNull();
      expect(checkResponseBody(kind, { step: 'failed', code: 'credential_missing' })).not.toBeNull();
    }
  });
});

describe('GitHub identities (KOR-47)', () => {
  const ID = '0190f000-0000-7000-8000-0000000000e1';
  const BODY = {
    token: 'ghp_x',
    login: 'octo-cat',
    user_id: 7,
    scopes: ['repo'],
    created_at: '2026-11-24T12:00:00.000Z',
  };
  const KEY = { alg: 'ssh-ed25519', seed: `${'A'.repeat(42)}w`, public: `ssh-ed25519 ${'A'.repeat(68)} key` };

  it('takes the source operator and the signing outcomes from the contracts', () => {
    const response = contract('github.connect.response.json') as {
      oneOf: { properties: { source?: { enum: string[] }; signing?: { enum: string[] } } }[];
    };
    expect([...SOURCES]).toEqual(response.oneOf[1]!.properties.source!.enum);
    expect([...SIGNING_OUTCOMES]).toEqual(response.oneOf[1]!.properties.signing!.enum);
  });

  it('accepts the request fields org_id, identity_id and signing_key', () => {
    expect(validRequestBody('github.connect', { org_id: ID, identity_id: ID, signing_key: true }, false)).toBe(true);
    expect(validRequestBody('github.connect', { token: 'x', signing_key: false }, false)).toBe(true);
    for (const bad of [{ org_id: 'org' }, { identity_id: ID.toUpperCase() }, { signing_key: 'yes' }]) {
      expect(validRequestBody('github.connect', bad, false)).toBe(false);
    }
  });

  it('accepts the identity, the signing outcome and a credential body in done', () => {
    const done = { step: 'done', login: 'octo-cat', source: 'operator', identity_id: ID, signing: 'scope_missing' };
    expect(checkResponseBody('github.connect', done)).toEqual(done);
    expect(checkResponseBody('github.connect', { ...done, body: BODY })).not.toBeNull();
    for (const bad of [
      { ...done, identity_id: 'x' },
      { ...done, signing: 'maybe' },
      { ...done, body: { ...BODY, token: undefined } },
    ]) {
      expect(checkResponseBody('github.connect', bad)).toBeNull();
    }
  });

  it('checks the credential body exactly', () => {
    expect(isGithubBody(BODY)).toBe(true);
    expect(isGithubBody({ ...BODY, source: 'operator', name: 'Octo Cat', signing_key: KEY })).toBe(true);
    expect(isGithubBody({ ...BODY, signing_key: { ...KEY, github_key_id: 9 } })).toBe(true);
    // the owner's release to workgroups (ADR-636)
    const wg = '01930001-0000-7000-8000-0000000000aa';
    expect(isGithubBody({ ...BODY, use: { wgs: [wg] } })).toBe(true);
    expect(isGithubBody({ ...BODY, use: { wgs: [] } })).toBe(true);
    for (const bad of [
      null,
      { ...BODY, extra: 1 },
      { ...BODY, token: 'a b' },
      { ...BODY, login: 'bad login' },
      { ...BODY, user_id: 0 },
      { ...BODY, scopes: 'repo' },
      { ...BODY, source: 'paste' },
      { ...BODY, created_at: 5 },
      { ...BODY, name: 'a <b>' },
      { ...BODY, signing_key: 'key' },
      { ...BODY, signing_key: { ...KEY, alg: 'ed25519' } },
      { ...BODY, signing_key: { ...KEY, seed: 'short' } },
      { ...BODY, signing_key: { ...KEY, public: 'ssh-rsa AAAA' } },
      { ...BODY, signing_key: { ...KEY, github_key_id: 0 } },
      { ...BODY, signing_key: { ...KEY, extra: 1 } },
      { ...BODY, use: 'all' },
      { ...BODY, use: { wgs: ['01930001-0000-7000-8000-0000000000aa'], all: true } },
      { ...BODY, use: { wgs: 'x' } },
      { ...BODY, use: { wgs: ['no-uuid'] } },
      { ...BODY, use: { wgs: ['01930001-0000-7000-8000-0000000000aa', '01930001-0000-7000-8000-0000000000aa'] } },
      {
        ...BODY,
        use: {
          wgs: Array.from(
            { length: 51 },
            (_, n) => `01930001-0000-7000-8000-0000000001${n.toString(16).padStart(2, '0')}`,
          ),
        },
      },
    ]) {
      expect(isGithubBody(bad)).toBe(false);
    }
  });
});

describe('github.pull_status (ADR-1316 work package P2)', () => {
  it('is no request kind: the hub keeps the state of pull requests itself and no device reads one', () => {
    expect(isRequestKind('github.pull_status')).toBe(false);
  });
});

describe('vnc.open (ADR-106)', () => {
  it('is neither sent nor read before its code registered (core/browser/takeover.ts), except its failure', () => {
    expect(isRequestKind('vnc.open')).toBe(true);
    const session = { kind: 'session', id: '0190f000-0000-7000-8000-0000000000e1' };
    expect(validRequestBody('vnc.open', session, false)).toBe(false);
    expect(validRequestBody('vnc.open', { kind: 'login', id: '0190f000-0000-7000-8000-0000000000e1' }, false)).toBe(
      false,
    );
    expect(checkResponseBody('vnc.open', { step: 'done', reason: 'closed' })).toBeNull();
    expect(checkResponseBody('vnc.open', { step: 'failed', code: 'no_screen' })).not.toBeNull();
  });
});

describe('mac.restore (ADR-325)', () => {
  it('is never sent by the browser, which reads only its failure', () => {
    expect(isRequestKind('mac.restore')).toBe(true);
    expect(validRequestBody('mac.restore', { box: 'mini-01' }, false)).toBe(false);
    expect(
      checkResponseBody('mac.restore', { step: 'done', box: 'mini-01', state: 'erasing', problem: null }),
    ).toBeNull();
    expect(checkResponseBody('mac.restore', { step: 'failed', code: 'forbidden' })).not.toBeNull();
  });
});

describe.each([
  ['claude.login', { mode: 'automatic' }],
  ['program.login', { kind: 'openai_subscription', mode: 'automatic' }],
] as const)('the options of a subscription login (%s, the order of 2026-12-27)', (kind, automatic) => {
  const subscription_id = '0190f000-0000-7000-8000-0000000000e1';
  const owner = '0190f000-0000-7000-8000-0000000000d1';
  const manual = { ...automatic, mode: 'manual' };
  const url = 'https://auth.example/device';

  it('take the same root and follow-ups', () => {
    const valid = (body: object, followUp = false) => validRequestBody(kind, body, followUp);
    const account = { name: 'Ada', consents: ['terms'] };
    for (const body of [
      manual,
      automatic,
      { ...manual, subscription_id, name: 'Second', note: 'for reviews', extended: true },
      { ...automatic, subscription_id, email: 'a@example.com', account, extended: true },
      { ...automatic, owner, subscription_id },
    ])
      expect(valid(body)).toBe(true);
    for (const body of [
      { ...automatic, mode: 'other' },
      { ...manual, extended: false },
      { ...manual, account },
      { ...automatic, email: 'no' },
      { ...automatic, subscription_id: 'x' },
      { ...automatic, owner: 'x', subscription_id },
      { ...automatic, other: 1 },
    ])
      expect(valid(body)).toBe(false);
    for (const body of [{ click: { x: 0, y: 1 } }, { relay: true }, { relay: true, owner }])
      expect(valid(body, true)).toBe(true);
    for (const body of [manual, { relay: false }, { click: { x: 2, y: 0 } }, { relay: true, owner: 'x' }])
      expect(valid(body, true)).toBe(false);
    // what the programs do not share: a manual login of the first one names the account's address, which its token does
    // not, and a code is pasted back for it only
    expect(valid({ ...manual, email: 'a@example.com' })).toBe(kind === 'claude.login');
    expect(valid({ code: 'abc' }, true)).toBe(kind === 'claude.login');
  });

  it('read the same steps', () => {
    const read = (body: object) => checkResponseBody(kind, body);
    for (const body of [
      { step: 'progress', stage: 'mail_code_received' },
      { step: 'verify', frame: 2 },
      { step: 'authorize', url, automation: 'failed', reason: 'human_check' },
      { step: 'done', email: 'a@example.com' },
      { step: 'done' },
      { step: 'failed', code: 'timeout' },
    ])
      expect(read(body)).toEqual(body);
    for (const body of [
      { step: 'progress', stage: 'other' },
      { step: 'verify', frame: 0 },
      { step: 'authorize', url, automation: 'worked' },
      { step: 'authorize', url, reason: 'other' },
      { step: 'done', email: 'no' },
      { step: 'done', token: 'never' },
    ])
      expect(read(body)).toBeNull();
    // only an account of the second program allows the sign-in with a code, or does not
    const off = { step: 'authorize', url, automation: 'failed', reason: 'device_code_off' };
    expect(read(off)).toEqual(kind === 'program.login' ? off : null);
  });
});

describe('program.login (the owner decision of 2026-12-14)', () => {
  it("takes only the second program's subscription and a token-free device-code login", () => {
    expect(isRequestKind('program.login')).toBe(true);
    expect(validRequestBody('program.login', { kind: 'openai_subscription' }, false)).toBe(true);
    expect(validRequestBody('program.login', { kind: 'openai_subscription' }, true)).toBe(false);
    expect(validRequestBody('program.login', { kind: 'google_subscription' }, false)).toBe(false);
    expect(validRequestBody('program.login', { kind: 'openai_api_key' }, false)).toBe(false);
    // an organization's one (ADR-1882) names its owner; either owner's the record, the label and the note only with it
    const [owner, subscription_id] = ['0190f000-0000-7000-8000-0000000000d1', '0190f000-0000-7000-8000-0000000000e1'];
    const valid = (more: object) => validRequestBody('program.login', { kind: 'openai_subscription', ...more }, false);
    const byId = { owner, subscription_id };
    const own = { subscription_id, name: 'Mine' };
    for (const body of [{ owner }, byId, { subscription_id }, { ...byId, name: 'Second' }, { ...byId, note: 'n' }, own])
      expect(valid(body)).toBe(true);
    for (const body of [
      { owner: 'x' },
      { owner, subscription_id: 'x' },
      { name: 'Mine' },
      { owner, name: 'Second' },
      { owner, note: 'for reviews' },
      { ...byId, name: '' },
      { ...byId, name: 'x'.repeat(65) },
      { ...byId, note: 'x'.repeat(501) },
      // its own mailbox only with the record, and only for the login that reads it
      { ...byId, mailbox: {} },
      { mode: 'automatic', mailbox: {} },
      { ...byId, mode: 'automatic', mailbox: 'x' },
      { ...byId, mode: 'automatic', mailbox: {} },
    ])
      expect(valid(body)).toBe(false);
    const authorize = { step: 'authorize', url: 'https://auth.example/device', user_code: 'ABCD-1234' };
    expect(checkResponseBody('program.login', authorize)).toEqual(authorize);
    expect(checkResponseBody('program.login', { step: 'authorize', url: 'https://auth.example/d' })).not.toBeNull();
    expect(checkResponseBody('program.login', { step: 'authorize', url: 'http://plain' })).toBeNull();
    expect(checkResponseBody('program.login', { step: 'authorize', url: 'https://x', user_code: 'a b' })).toBeNull();
    expect(checkResponseBody('program.login', { step: 'done' })).toEqual({ step: 'done' });
    expect(checkResponseBody('program.login', { step: 'done', token: 'never' })).toBeNull();
    expect(checkResponseBody('program.login', { step: 'failed', code: 'login_cli_failed' })).not.toBeNull();
  });
});

describe('telegram.link without its checks (ADR-706)', () => {
  // the checks of the request and of `done` load with `core/credentials/telegram.ts` (tests/core/credentials/
  // telegram.test.ts); a failure is checked here, as for every kind
  it('refuses every body until core/credentials/telegram.ts registered the kind, except a failure', () => {
    expect(isRequestKind('telegram.link')).toBe(true);
    expect(validRequestBody('telegram.link', { code_hash: 'q'.repeat(42) + 'A' }, false)).toBe(false);
    expect(checkResponseBody('telegram.link', { step: 'done' })).toBeNull();
    for (const code of ['upstream_error', 'timeout', 'busy', 'credential_missing'])
      expect(checkResponseBody('telegram.link', { step: 'failed', code }), code).toEqual({ step: 'failed', code });
    expect(checkResponseBody('telegram.link', { step: 'failed', code: 'bot_in_use' })).toBeNull();
    expect(checkResponseBody('telegram.link', { step: 'failed', code: 'busy', user_id: 1 })).toBeNull();
  });
});

describe('process.profile, terminal.attach (ADR-544) and browser.operate (ADR-5285)', () => {
  it('are never sent by the browser, which reads only their failure', () => {
    for (const kind of ['process.profile', 'terminal.attach', 'browser.operate'] as const) {
      expect(isRequestKind(kind)).toBe(true);
      expect(validRequestBody(kind, { session: '0190f000-0000-7000-8000-0000000000e1' }, false)).toBe(false);
      expect(checkResponseBody(kind, { step: 'terminal', key: 'x', host_key: 'y' })).toBeNull();
    }
    expect(checkResponseBody('terminal.attach', { step: 'failed', code: 'no_terminal' })).not.toBeNull();
    expect(checkResponseBody('browser.operate', { step: 'failed', code: 'no_session' })).not.toBeNull();
  });
});

describe('mailbox.signin and telegram.signin (ADR-4749 D15)', () => {
  it('are never sent by the browser, which reads no step of them', () => {
    for (const kind of ['mailbox.signin', 'telegram.signin'] as const) {
      expect(isRequestKind(kind)).toBe(true);
      expect(validRequestBody(kind, { callback: 'http://127.0.0.1:50000/?code=c&state=s' }, true)).toBe(false);
      expect(validRequestBody(kind, { code: '12345' }, true)).toBe(false);
      expect(checkResponseBody(kind, { step: 'authorize', url: 'https://login.example/authorize' })).toBeNull();
      expect(checkResponseBody(kind, { step: 'code' })).toBeNull();
      expect(checkResponseBody(kind, { step: 'done', refresh_token: 'r' })).toBeNull();
    }
  });
});
