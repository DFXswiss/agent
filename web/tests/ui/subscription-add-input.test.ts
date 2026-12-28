// KOR-73 (ADR-100): the login input of "Add a subscription" for every combination of mailbox and account data,
// alike for the subscriptions of both providers.
import { describe, expect, it } from 'vitest';
import { addInput } from '../../src/ui/subscriptions/AddSubscription';
import { EMPTY_ACCOUNT, EMPTY_MAILBOX } from '../../src/ui/subscriptions/fields';

const MAILBOX = {
  ...EMPTY_MAILBOX,
  host: 'imap.example.com',
  user: 'a@example.com',
  password: 'pw',
  email: 'a@example.com',
};
const ACCOUNT = { ...EMPTY_ACCOUNT, on: true, name: 'Ada', consents: ['terms'] as const };
const FORM = {
  name: 'Team',
  note: '',
  automatic: false,
  email: '',
  mailbox: EMPTY_MAILBOX,
  account: EMPTY_ACCOUNT,
  orgs: [],
};

describe.each(['claude', 'openai'] as const)('addInput of a subscription of %s', (program) => {
  it('builds the single login without a parallel device', () => {
    expect(addInput('id', FORM, false, program)).toMatchObject({ mode: 'manual' });
    expect(addInput('id', { ...FORM, automatic: true }, false, program)).toMatchObject({ mode: 'automatic' });
    // a name is optional for both providers: the address titles a subscription
    expect(addInput('id', { ...FORM, name: '' }, false, program)).toMatchObject({ mode: 'manual', name: '' });
    expect(addInput('id', { ...FORM, name: 'n'.repeat(65) }, false, program)).toBeNull();
    expect(addInput('id', { ...FORM, note: 'for reviews' }, false, program)).toMatchObject({ note: 'for reviews' });
    expect(addInput('id', { ...FORM, note: 'n'.repeat(501) }, false, program)).toBeNull();
    expect(addInput('id', { ...FORM, automatic: true, email: 'no-at-sign' }, false, program)).toBeNull();
    const long = `${'a'.repeat(64)}@${'b'.repeat(190)}`;
    expect(addInput('id', { ...FORM, automatic: true, email: long }, false, program)).toBeNull();
    expect(addInput('id', { ...FORM, automatic: true, email: 'a@example.com' }, false, program)).toMatchObject({
      email: 'a@example.com',
    });
  });

  it('logs in by link and code without a mailbox and ignores account data then', () => {
    const input = addInput('id', { ...FORM, account: { ...ACCOUNT, name: '' } }, true, program);
    expect(input).toMatchObject({ mode: 'manual', create: { name: 'Team' } });
    expect(input).not.toHaveProperty('account');
  });

  it('logs in automatically with the own mailbox, with and without account data', () => {
    const plain = addInput('id', { ...FORM, mailbox: MAILBOX, email: 'a@example.com' }, true, program);
    expect(plain).toMatchObject({ mode: 'automatic', email: 'a@example.com' });
    expect(plain).not.toHaveProperty('account');
    expect(addInput('id', { ...FORM, mailbox: MAILBOX, account: ACCOUNT }, true, program)).toMatchObject({
      account: { name: 'Ada', consents: ['terms'] },
    });
  });

  it('is not valid with a half-filled mailbox or invalid account data', () => {
    expect(addInput('id', { ...FORM, mailbox: { ...MAILBOX, password: '' } }, true, program)).toBeNull();
    expect(addInput('id', { ...FORM, mailbox: MAILBOX, account: { ...ACCOUNT, name: '' } }, true, program)).toBeNull();
  });
});
