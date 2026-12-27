// Settings section "Organization skills" (06-web.md section 8.2b, ADR-433 section 6): the organization's source, the
// workgroup overrides, the source each workgroup uses and the link to the starts in the org audit; admins set and
// remove a source, members read it; form errors, refused saves and failed reads are named.
import { fireEvent, screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { putEvents, type EventEntry } from '../../src/core/store/slices/events';
import { ensureOrg, orgEntry } from '../../src/core/store/slices/orgs';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { routes as skillsRoutes } from '../../src/ui/screens/org-skills/routes';
import { OrgSkillsSection, section } from '../../src/ui/settings/sections/org-skills';
import { skillsText } from '../../src/ui/chat-items/session.status';
import { taskWorld, type TaskWorld } from '../core/tasks/world';
import { mount } from './chat-world';

const SOURCE = { repo: 'example-org/team-skills', ref: 'main', manifest: 'skills.json' };

function entry(t: TaskWorld, seq: number, ref: string, body: unknown): EventEntry {
  const header = { kind: 'settings.skills', author: t.me.id, id: `s${seq}`, ref };
  return {
    org: t.org,
    scopeId: t.org,
    scopeSeq: seq,
    receivedAt: null,
    event: { header },
    status: 'verified',
    code: null,
    header,
    body,
  };
}

async function world(options: { member?: boolean } = {}): Promise<TaskWorld> {
  const t = await taskWorld({ member: options.member === true });
  setActiveOrg(t.store, t.org);
  t.client.on(`GET /v1/scopes/${t.org}/events`, () => ({ events: [], next_before: null, head: 0 }));
  t.client.on(`GET /v1/orgs/${t.org}/audit`, () => ({ rows: [] }));
  t.client.on('POST /v1/events', (body) => {
    const event = (body as { events: { event: { header: { id: string } } }[] }).events[0]!.event;
    return { results: [{ id: event.header.id, scope_id: t.org, scope_seq: 30 }] };
  });
  return t;
}

const page = (t: TaskWorld) => mount(t, [{ path: '/settings', element: <OrgSkillsSection /> }], '/settings');

describe('registration', () => {
  it('registers the section after the personal rules', () => {
    expect(section).toMatchObject({ id: 'org-skills', order: 32, titleKey: 'settings.skills.title' });
  });

  it('shows the section on the page "Organization skills" of the organization (/o/:org/skills)', async () => {
    const t = await world();
    mount(
      t,
      skillsRoutes.map((route) => ({ path: route.path!, element: route.element })),
      `/o/${t.org}/skills`,
    );
    expect(await screen.findByTestId('settings.page')).toHaveAttribute('data-page', 'skills');
    expect(await screen.findByTestId('skills.org-source')).toHaveTextContent('No source');
    expect(screen.queryByTestId('settings.sign-out')).toBeNull();
  });
});

describe('the section', () => {
  it('lets an admin set and remove the organization source', async () => {
    const t = await world();
    page(t);
    expect(await screen.findByTestId('skills.org-source')).toHaveTextContent('No source');
    expect(screen.getByTestId('skills.remove')).toBeDisabled();
    fireEvent.change(screen.getByTestId('skills.repo'), { target: { value: 'not a repo' } });
    fireEvent.click(screen.getByTestId('skills.save'));
    expect(await screen.findByTestId('skills.field-invalid')).toHaveAttribute('data-field', 'repo');
    fireEvent.change(screen.getByTestId('skills.repo'), { target: { value: SOURCE.repo } });
    fireEvent.change(screen.getByTestId('skills.ref'), { target: { value: SOURCE.ref } });
    fireEvent.change(screen.getByTestId('skills.manifest'), { target: { value: SOURCE.manifest } });
    fireEvent.click(screen.getByTestId('skills.save'));
    expect(await screen.findByTestId('skills.saved')).toBeInTheDocument();
    expect(t.client.of('POST /v1/events')).toHaveLength(1);
    putEvents(t.store, t.org, [entry(t, 30, t.org, { source: SOURCE })]);
    expect(await screen.findByText('example-org/team-skills @ main – skills.json')).toBeInTheDocument();
    fireEvent.click(screen.getByTestId('skills.remove'));
    expect(await screen.findByTestId('skills.removed')).toBeInTheDocument();
  });

  it('sets a workgroup override and names a refused save', async () => {
    const t = await world();
    page(t);
    fireEvent.change(await screen.findByTestId('skills.target'), { target: { value: t.wg } });
    for (const [field, value] of Object.entries(SOURCE))
      fireEvent.change(screen.getByTestId(`skills.${field}`), { target: { value } });
    t.client.on('POST /v1/events', () => {
      throw new HubError('forbidden', 403);
    });
    fireEvent.click(screen.getByTestId('skills.save'));
    expect(await screen.findByTestId('skills.save-failed')).toHaveAttribute('data-code', 'forbidden');
  });

  it('names the code of a save the browser itself refuses (review 1 of #433)', async () => {
    const t = await world();
    page(t);
    await screen.findByTestId('skills.form');
    for (const [field, value] of Object.entries(SOURCE))
      fireEvent.change(screen.getByTestId(`skills.${field}`), { target: { value } });
    // the browser holds no key of the organization's current epoch: the save is refused before anything is sent
    (orgEntry(t.store.getState().orgs, t.org).keys as Map<string, unknown>).clear();
    fireEvent.click(screen.getByTestId('skills.save'));
    expect(await screen.findByTestId('skills.save-failed')).toHaveAttribute('data-code', 'epoch_stale');
    expect(t.client.of('POST /v1/events')).toHaveLength(0);
  });

  it('shows a member the sources a workgroup uses, read-only', async () => {
    const t = await world({ member: true });
    putEvents(t.store, t.org, [entry(t, 4, t.org, { source: SOURCE }), entry(t, 5, t.wg, { source: 'broken' })]);
    page(t);
    expect(await screen.findByTestId('skills.read-only')).toBeInTheDocument();
    expect(screen.queryByTestId('skills.form')).toBeNull();
    const rows = screen.getAllByTestId('skills.wg');
    const own = rows.find((row) => row.getAttribute('data-wg') === t.wg)!;
    expect(own).toHaveAttribute('data-origin', 'wg');
    expect(screen.getByTestId('skills.wg-source')).toHaveAttribute('data-status', 'invalid');
    putEvents(t.store, t.org, [entry(t, 6, t.wg, { source: null })]);
    await waitFor(() => expect(own).toHaveAttribute('data-origin', 'org'));
    expect(own).toHaveTextContent("The organization's source");
    putEvents(t.store, t.org, [entry(t, 7, t.org, { source: null })]);
    await waitFor(() => expect(own).toHaveAttribute('data-origin', 'none'));
  });

  it('links the starts to the audit of the organization instead of showing them twice (E-61)', async () => {
    const t = await world();
    page(t);
    const link = await screen.findByTestId('skills.audit-link');
    expect(link).toHaveAttribute('href', `/o/${t.org}/audit?action=session.skills`);
    expect(screen.getByTestId('skills.audit')).toHaveTextContent('the audit of the organization');
    // who reads the skills is said in the open, how they work is behind the (i) beside the organization
    expect(screen.getByTestId('skills.readers')).toHaveTextContent('Every session that uses a source');
    fireEvent.click(screen.getByTestId('skills.info'));
    expect(screen.getByTestId('skills.info.text')).toHaveTextContent('Without a source no session gets skills.');
    fireEvent.click(screen.getByTestId('skills.info.close'));
    // the section reads no audit rows itself
    expect(t.client.of(`GET /v1/orgs/${t.org}/audit`)).toHaveLength(0);
  });

  it('still shows the section when the sources cannot be read', async () => {
    const t = await world();
    t.client.on(`GET /v1/scopes/${t.org}/events`, () => {
      throw new HubError('unavailable', 503);
    });
    page(t);
    expect(await screen.findByTestId('skills.org-source')).toHaveTextContent('No source');
    await waitFor(() => expect(t.client.of(`GET /v1/scopes/${t.org}/events`).length).toBeGreaterThan(0));
  });

  it('waits for the verified log and shows nothing without an active organization', async () => {
    const t = await world();
    ensureOrg(t.store, 'other-org');
    setActiveOrg(t.store, 'other-org');
    page(t);
    expect(await screen.findByTestId('skills.loading')).toBeInTheDocument();
    setActiveOrg(t.store, null);
    await waitFor(() => expect(screen.queryByTestId('skills.loading')).toBeNull());
  });
});

describe('the chat line of a start', () => {
  const t = (key: string, params: Record<string, string | number> = {}) => `${key} ${JSON.stringify(params)}`;

  it('names the source, the commit and the number of skills, or the error', () => {
    const body = {
      state: 'skills',
      outcome: 'loaded',
      repo: 'a/b',
      ref: 'main',
      sha: 'd'.repeat(40),
      skills: ['x', 'y'],
    };
    expect(skillsText(body, t)).toBe(
      `task.chat.status.skills.loaded ${JSON.stringify({ repo: 'a/b', ref: 'main', sha: 'd'.repeat(12), count: 2 })}`,
    );
    expect(skillsText({ state: 'skills', outcome: 'failed', repo: 'a/b', ref: 'main', error: 'symlink' }, t)).toBe(
      `task.chat.status.skills.failed ${JSON.stringify({ repo: 'a/b', ref: 'main', error: 'symlink' })}`,
    );
    expect(skillsText({ outcome: 'loaded', skills: 'x' }, t)).toContain('"count":0');
    // a setting this device cannot read names no source
    const unreadable = { state: 'skills', outcome: 'failed', repo: null, ref: null, error: 'settings_unreadable' };
    expect(skillsText(unreadable, t)).toBe(
      `task.chat.status.skills.unreadable ${JSON.stringify({ error: 'settings_unreadable' })}`,
    );
  });
});
