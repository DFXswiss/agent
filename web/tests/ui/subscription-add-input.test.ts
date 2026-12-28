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
    expect(addInput('id', FORM, false, program)).toEqual({
      login: { program, subscriptionId: 'id', mode: 'manual', name: 'Team', note: '' },
      orgs: [],
    });
    const login = (form: object) => addInput('id', { ...FORM, ...form }, false, program)?.login;
    expect(login({ automatic: true })).toMatchObject({ mode: 'automatic' });
    // a name is optional for both providers: the address titles a subscription
    expect(login({ name: '' })).toMatchObject({ mode: 'manual', name: '' });
    expect(login({ name: 'n'.repeat(65) })).toBeUndefined();
    expect(login({ note: 'for reviews' })).toMatchObject({ note: 'for reviews' });
    expect(login({ note: 'n'.repeat(501) })).toBeUndefined();
    expect(login({ automatic: true, email: 'no-at-sign' })).toBeUndefined();
    expect(login({ automatic: true, email: `${'a'.repeat(64)}@${'b'.repeat(190)}` })).toBeUndefined();
    expect(login({ automatic: true, email: 'a@example.com' })).toMatchObject({
      email: 'a@example.com',
    });
  });

  it('takes neither an address nor account data for a login by link and code', () => {
    const form = { ...FORM, email: 'a@example.com', account: { ...ACCOUNT, name: '' } };
    expect(addInput('id', form, true, program)?.login).toEqual({
      program,
      subscriptionId: 'id',
      mode: 'manual',
      name: 'Team',
      note: '',
    });
  });

  it('needs no address: the record names the one the account itself has', () => {
    expect(addInput('id', FORM, true, program)).not.toBeNull();
    expect(addInput('id', { ...FORM, automatic: true, email: '  ' }, true, program)).not.toBeNull();
  });

  it('logs in automatically with the own mailbox and keeps the organizations for after the login', () => {
    const input = addInput('id', { ...FORM, mailbox: MAILBOX, orgs: ['org-1'] }, true, program);
    const mailbox = {
      imap_host: 'imap.example.com',
      imap_port: 993,
      imap_user: 'a@example.com',
      imap_password: 'pw',
      email: 'a@example.com',
    };
    expect(input).toEqual({
      login: { program, subscriptionId: 'id', mode: 'automatic', name: 'Team', note: '', mailbox },
      orgs: ['org-1'],
    });
  });

  it('logs in automatically with and without account data', () => {
    const plain = addInput('id', { ...FORM, automatic: true, email: 'a@example.com' }, true, program);
    expect(plain?.login).toMatchObject({ mode: 'automatic', email: 'a@example.com' });
    expect(plain?.login).not.toHaveProperty('account');
    expect(addInput('id', { ...FORM, automatic: true, account: ACCOUNT }, true, program)?.login).toMatchObject({
      account: { name: 'Ada', consents: ['terms'] },
    });
  });

  it('is not valid with a half-filled mailbox or invalid account data', () => {
    expect(addInput('id', { ...FORM, mailbox: { ...MAILBOX, password: '' } }, true, program)).toBeNull();
    expect(addInput('id', { ...FORM, automatic: true, account: { ...ACCOUNT, name: '' } }, true, program)).toBeNull();
  });
});
