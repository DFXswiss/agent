// Settings section "Personal rules" (ADR-344 section 6, rule E-48): the user's rules as a `personal_rules` credential
// record, sealed in the browser under the user's `CK`; load, save, remove, a record that does not open, failures.
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { openCredential } from '../../src/core/crypto/credential';
import { loadPersonalRules, removePersonalRules, savePersonalRules } from '../../src/core/credentials/rules';
import { RULES_MAX_CHARS, isPersonalRulesBody, summarize, validBody } from '../../src/core/credentials/records';
import { parseJson } from '../../src/core/encoding/json';
import { HubError } from '../../src/core/net/signedFetch';
import { CredentialsSection } from '../../src/ui/settings/sections/credentials';
import { PersonalRulesSection, section } from '../../src/ui/settings/sections/personal-rules';
import { credWorld as baseWorld, type CredWorld, seed } from '../core/credentials/world';
import { actor } from '../core/log/world';
import { mount } from './chat-world';

const TEXT = '# Mine\n\n- Answer in German.';

/** The credential world with the hub routes of the kind `personal_rules`. */
async function credWorld(): Promise<CredWorld> {
  const t = await baseWorld();
  const kind = 'personal_rules';
  t.client.on(`GET /v1/me/credentials/${kind}`, () => {
    const found = t.hub.records.get(kind);
    if (found === undefined) throw new HubError('not_found', 404);
    return { record: found.record };
  });
  t.client.on(`PUT /v1/me/credentials/${kind}`, (body) => t.hub.put(kind, body as never));
  t.client.on(`DELETE /v1/me/credentials/${kind}`, () => {
    if (!t.hub.records.delete(kind)) throw new HubError('not_found', 404);
    return {};
  });
  return t;
}

const page = (t: CredWorld) => mount(t, [{ path: '/settings', element: <PersonalRulesSection /> }], '/settings');

async function storedText(t: CredWorld): Promise<unknown> {
  const record = t.hub.records.get('personal_rules')!.record;
  const body = parseJson(await openCredential(t.credKey, record, t.me.identity.sigPublic()));
  return (body as { text: unknown }).text;
}

describe('registration', () => {
  it('registers the section after the agents', () => {
    expect(section).toMatchObject({ id: 'personal-rules', order: 30, titleKey: 'settings.rules.title' });
  });
});

describe('core', () => {
  it('checks bodies like the contract and summarizes them by length', () => {
    expect(validBody('personal_rules', { text: 'a' })).toBe(true);
    expect(validBody('personal_rules', { text: 'x'.repeat(RULES_MAX_CHARS) })).toBe(true);
    for (const text of ['', ' \n', 'a\u0000', 'x'.repeat(RULES_MAX_CHARS + 1), 7]) {
      expect(isPersonalRulesBody({ text })).toBe(false);
    }
    expect(isPersonalRulesBody({ text: 'a', more: 1 })).toBe(false);
    expect(summarize('personal_rules', { text: 'äb😀' })).toEqual({ kind: 'personal_rules', characters: 3 });
  });

  it('loads, saves without trailing white space and removes', async () => {
    const t = await credWorld();
    expect(await loadPersonalRules(t.context)).toEqual({ status: 'none' });
    expect(await savePersonalRules(t.context, `${TEXT}\n\n`)).toBe(1);
    expect(await storedText(t)).toBe(TEXT);
    expect(await loadPersonalRules(t.context)).toEqual({ status: 'stored', text: TEXT, version: 1 });
    await removePersonalRules(t.context);
    await removePersonalRules(t.context); // 404 counts as done
    expect(await loadPersonalRules(t.context)).toEqual({ status: 'none' });
  });

  it('names a record that does not open, with the version of its header when there is one', async () => {
    const t = await credWorld();
    await seed(t, 'personal_rules', { text: ' ' }, { version: 4 });
    expect(await loadPersonalRules(t.context)).toEqual({ status: 'unverifiable', code: 'params_invalid', version: 4 });
    t.hub.records.set('personal_rules', { ...t.hub.records.get('personal_rules')!, record: 'junk' as never });
    expect(await loadPersonalRules(t.context)).toMatchObject({ status: 'unverifiable', version: null });
  });

  it('refuses without a signed-in user', async () => {
    const t = await credWorld();
    t.store.update('me', (me) => ({ ...me, userId: null }));
    await expect(loadPersonalRules(t.context)).rejects.toMatchObject({ code: 'unauthorized' });
  });
});

describe('credentials list', () => {
  it('lists the rules with their length and where they are edited, never their text', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    await seed(t, 'personal_rules', { text: TEXT });
    mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings');
    expect(await screen.findByTestId('credentials.item.personal_rules.detail')).toHaveTextContent(
      `${[...TEXT].length} characters (edit them under Personal rules)`,
    );
    expect(document.body.innerHTML).not.toContain('Answer in German');
  });
});

describe('section', () => {
  it('edits, saves and removes the rules', async () => {
    const t = await credWorld();
    page(t);
    expect(screen.getByTestId('rules.loading')).toBeVisible();
    const input = await screen.findByTestId('rules.input');
    expect(screen.getByTestId('rules.section')).toHaveAttribute('data-status', 'none');
    expect(screen.queryByTestId('rules.remove')).toBeNull();
    expect(screen.getByTestId('rules.save')).toBeDisabled();
    fireEvent.change(input, { target: { value: `${TEXT}\n` } });
    // the count stands only near the limit (the design shows none)
    expect(screen.queryByTestId('rules.count')).toBeNull();
    fireEvent.click(screen.getByTestId('rules.save'));
    expect(await screen.findByTestId('rules.saved')).toHaveTextContent('New sessions read these rules');
    expect(screen.getByTestId('rules.version')).toHaveTextContent('Version 1');
    expect(screen.getByTestId('rules.input')).toHaveValue(TEXT);
    expect(await storedText(t)).toBe(TEXT);
    fireEvent.click(screen.getByTestId('rules.remove'));
    expect(await screen.findByTestId('rules.removed')).toBeVisible();
    expect(screen.getByTestId('rules.input')).toHaveValue('');
    expect(t.hub.records.has('personal_rules')).toBe(false);
  });

  it('shows stored rules and marks a text over the bound', async () => {
    const t = await credWorld();
    await seed(t, 'personal_rules', { text: TEXT }, { version: 2 });
    page(t);
    expect(await screen.findByTestId('rules.input')).toHaveValue(TEXT);
    expect(screen.getByTestId('rules.version')).toHaveTextContent('Version 2');
    // near the bound the count stands quietly, and the text can still be saved
    fireEvent.change(screen.getByTestId('rules.input'), { target: { value: 'x'.repeat(RULES_MAX_CHARS) } });
    expect(screen.getByTestId('rules.count')).toHaveClass('text-gray-500');
    expect(screen.getByTestId('rules.count')).not.toHaveClass('text-red-800');
    expect(screen.getByTestId('rules.save')).toBeEnabled();
    fireEvent.change(screen.getByTestId('rules.input'), { target: { value: 'x'.repeat(RULES_MAX_CHARS + 1) } });
    expect(screen.getByTestId('rules.count')).toHaveClass('text-red-800');
    expect(screen.getByTestId('rules.save')).toBeDisabled();
  });

  it('names rules that do not open and replaces them', async () => {
    const t = await credWorld();
    await seed(t, 'personal_rules', { text: '\n' });
    page(t);
    expect(await screen.findByTestId('rules.unverifiable')).toHaveAttribute('data-code', 'params_invalid');
    expect(screen.getByTestId('rules.input')).toHaveValue('');
    fireEvent.change(screen.getByTestId('rules.input'), { target: { value: TEXT } });
    fireEvent.click(screen.getByTestId('rules.save'));
    expect(await screen.findByTestId('rules.saved')).toBeVisible();
    expect(await storedText(t)).toBe(TEXT);
  });

  it('names the repair for rules whose author is no writer any more', async () => {
    // ADR-082 §9.14: "not verifiable" with the catalog's text, not "remove them", which would lose the record
    const t = await credWorld();
    await seed(t, 'personal_rules', { text: TEXT }, { author: await actor('replaced agent') });
    page(t);
    const shown = await screen.findByTestId('rules.unverifiable');
    expect(shown).toHaveAttribute('data-code', 'author_not_writer');
    expect(shown).toHaveTextContent('Not verifiable (author_not_writer):');
    expect(shown).toHaveTextContent('credentials rotate --force');
    expect(shown).not.toHaveTextContent('or remove them');
  });

  it('reports a failed load and loads again', async () => {
    const t = await credWorld();
    let fail = true;
    t.client.on('GET /v1/me/credentials/personal_rules', () => {
      if (fail) throw new HubError('unavailable', 503);
      throw new HubError('not_found', 404);
    });
    page(t);
    expect(await screen.findByTestId('rules.load-failed')).toHaveAttribute('data-code', 'unavailable');
    fail = false;
    fireEvent.click(screen.getByTestId('rules.reload'));
    expect(await screen.findByTestId('rules.input')).toBeVisible();
  });

  it('reports a failed save and a failed removal', async () => {
    const t = await credWorld();
    await seed(t, 'personal_rules', { text: TEXT });
    t.client.on('PUT /v1/me/credentials/personal_rules', () => {
      throw new HubError('forbidden', 403);
    });
    t.client.on('DELETE /v1/me/credentials/personal_rules', () => {
      throw new HubError('unavailable', 503);
    });
    page(t);
    fireEvent.click(await screen.findByTestId('rules.save'));
    expect(await screen.findByTestId('rules.save-failed')).toHaveAttribute('data-code', 'forbidden');
    fireEvent.click(screen.getByTestId('rules.remove'));
    expect(await screen.findByTestId('rules.remove-failed')).toHaveAttribute('data-code', 'unavailable');
    await waitFor(() => expect(screen.getByTestId('rules.remove')).not.toBeDisabled());
  });
});
