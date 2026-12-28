// KOR-73 (ADR-100): the login input of "Add a subscription" for every combination of mailbox and account data.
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

describe('addInput', () => {
  it('builds the single login without a parallel device', () => {
    expect(addInput('id', FORM, false)).toEqual({
      login: { subscriptionId: 'id', mode: 'manual', name: 'Team', note: '' },
      orgs: [],
    });
    expect(addInput('id', { ...FORM, automatic: true }, false)?.login).toMatchObject({ mode: 'automatic' });
    expect(addInput('id', { ...FORM, name: '' }, false)).toBeNull();
    expect(addInput('id', { ...FORM, note: 'for reviews' }, false)?.login).toMatchObject({ note: 'for reviews' });
    expect(addInput('id', { ...FORM, note: 'n'.repeat(501) }, false)).toBeNull();
    expect(addInput('id', { ...FORM, automatic: true, email: 'no-at-sign' }, false)).toBeNull();
    const long = `${'a'.repeat(64)}@${'b'.repeat(190)}`;
    expect(addInput('id', { ...FORM, automatic: true, email: long }, false)).toBeNull();
    expect(addInput('id', { ...FORM, automatic: true, email: 'a@example.com' }, false)?.login).toMatchObject({
      email: 'a@example.com',
    });
  });

  it('takes neither an address nor account data for a login by link and code', () => {
    const input = addInput('id', { ...FORM, email: 'a@example.com', account: { ...ACCOUNT, name: '' } }, true);
    expect(input?.login).toEqual({ subscriptionId: 'id', mode: 'manual', name: 'Team', note: '' });
  });

  it('needs no address: the record names the one the account itself has', () => {
    expect(addInput('id', FORM, true)).not.toBeNull();
    expect(addInput('id', { ...FORM, automatic: true, email: '  ' }, true)).not.toBeNull();
  });

  it('logs in automatically with the own mailbox and keeps the organizations for after the login', () => {
    const input = addInput('id', { ...FORM, mailbox: MAILBOX, orgs: ['org-1'] }, true);
    const mailbox = {
      imap_host: 'imap.example.com',
      imap_port: 993,
      imap_user: 'a@example.com',
      imap_password: 'pw',
      email: 'a@example.com',
    };
    expect(input).toEqual({
      login: { subscriptionId: 'id', mode: 'automatic', name: 'Team', note: '', mailbox },
      orgs: ['org-1'],
    });
  });

  it('logs in automatically with and without account data', () => {
    const plain = addInput('id', { ...FORM, automatic: true, email: 'a@example.com' }, true);
    expect(plain?.login).toMatchObject({ mode: 'automatic', email: 'a@example.com' });
    expect(plain?.login).not.toHaveProperty('account');
    expect(addInput('id', { ...FORM, automatic: true, account: ACCOUNT }, true)?.login).toMatchObject({
      account: { name: 'Ada', consents: ['terms'] },
    });
  });

  it('is not valid with a half-filled mailbox or invalid account data', () => {
    expect(addInput('id', { ...FORM, mailbox: { ...MAILBOX, password: '' } }, true)).toBeNull();
    expect(addInput('id', { ...FORM, automatic: true, account: { ...ACCOUNT, name: '' } }, true)).toBeNull();
  });
});
