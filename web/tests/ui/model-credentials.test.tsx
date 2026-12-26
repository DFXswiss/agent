// The parts of the family `google` on the page "Model access" (ADR-1027): what the hub holds is shown (never a key), a
// key is saved, replaced and removed, and the check runs on the central executor; the subscription login awaits the
// owner's decision (no login offered). The family `openai` has no part here any more (the owner decision of
// 2026-12-14: its records live under `CK`, `credentials-program.test.tsx`); a record of it the hub still holds from
// before is only shown and removable. The core of `core/credentials/central.ts` is replaced by doubles here; it has
// its own tests.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { createStore } from '../../src/core/store';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { WEB_DIR } from '../helpers';
import { HubError } from '../../src/core/net/signedFetch';
import type { RequestView } from '../../src/core/requests/client';
import { I18nProvider } from '../../src/ui/i18n';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { appStandIn } from './app-stand-in';

const core = vi.hoisted(() => ({
  listed: [] as unknown[],
  list: vi.fn(),
  put: vi.fn(),
  remove: vi.fn(),
  check: vi.fn(),
  login: vi.fn(),
}));
const views = vi.hoisted(() => ({ view: null as RequestView | null }));

vi.mock('../../src/core/credentials/central', () => ({
  listModelCredentials: core.list,
  putModelCredential: core.put,
  removeModelCredential: core.remove,
  startModelCheck: core.check,
  startModelLogin: core.login,
}));
vi.mock('../../src/ui/settings/sections/credentials/useRequestView', () => ({
  useRequestView: () => ({ view: views.view, readError: null }),
}));

const { ModelAccess } = await import('../../src/ui/settings/sections/credentials/ModelAccess');

const SECRET = 'sk-not-a-real-key-123';
const stored = (kind: string, usable = true) => ({
  id: `id-${kind}`,
  kind,
  version: 2,
  usable,
  recipients: ['central'],
  createdAt: 't',
  updatedAt: 't',
});
const prepared = { id: 'r1', kind: 'model.check', follows: '', device: {}, envelope: {} };

function view(body: unknown): RequestView {
  return {
    state: 'answered',
    responses: [{ seq: 1, status: 'verified', final: true, at: 0, body }],
  } as unknown as RequestView;
}

const ORG = 'org-1';
const WG = 'wg-1';
/** The rows of `agent_combinations` as the contract's fixture publishes them (with `held`). */
const FIXTURE = JSON.parse(
  readFileSync(
    join(WEB_DIR, '..', 'contracts/fixtures/api/workgroup-agent-default-put.response/valid/basic.json'),
    'utf8',
  ),
) as { agent_combinations: Record<string, unknown>[] };
const hub = vi.hoisted(() => ({ workgroup: (): unknown => ({}), reads: [] as string[] }));

/** The section; `again` renders it once more with the same app (the double's next request view shows). `org` false:
 *  no active organization, `unverified`: one without a verified log (nothing to read `held` from). */
function page(org: boolean | 'unverified' = true) {
  const store = createStore();
  if (org !== false) setActiveOrg(store, ORG);
  if (org === true) {
    store.update('orgs', (orgs) => ({
      ...orgs,
      byId: { ...orgs.byId, [ORG]: { log: { state: { defaultWg: WG } } } as never },
    }));
  }
  const client = {
    request: async (method: string, target: string) => {
      hub.reads.push(`${method} ${target}`);
      return hub.workgroup();
    },
  };
  const app = { store, tasks: { client } };
  const i18n = createI18n('en');
  const tree = () => (
    <AppEnvProvider value={{ app: appStandIn(app), credentials: {} as never, origin: 'https://hub.example' }}>
      <I18nProvider value={{ ...i18n }}>
        <ModelAccess />
      </I18nProvider>
    </AppEnvProvider>
  );
  const shown = render(tree());
  return { again: () => shown.rerender(tree()) };
}

beforeEach(() => {
  vi.clearAllMocks();
  core.listed = [];
  views.view = null;
  core.list.mockImplementation(async () => ({ credentials: core.listed, executors: [] }));
  core.put.mockResolvedValue(1);
  core.remove.mockResolvedValue(undefined);
  core.check.mockResolvedValue(prepared);
  core.login.mockResolvedValue(prepared);
  hub.reads = [];
  hub.workgroup = () => ({ devices: [], agent_combinations: FIXTURE.agent_combinations });
});

describe('model access of the family google', () => {
  it('shows the two parts with what the hub holds and saves a key without showing it again', async () => {
    core.listed = [stored('google_subscription', false)];
    page();
    expect(screen.getByTestId('model.loading')).toBeInTheDocument();
    await screen.findByTestId('model');
    expect(screen.getByTestId('model.intro')).toHaveTextContent('Only the central executor of the platform can read');
    expect(screen.getByTestId('model.google_subscription.stored')).toHaveAttribute('data-usable', 'false');
    expect(screen.getByTestId('model.google_api_key.none')).toBeInTheDocument();
    // the second program's family has no part here: its records are under `CK` in the credentials section
    for (const kind of ['openai_api_key', 'openai_subscription'])
      expect(screen.queryByTestId(`model.${kind}`)).toBeNull();
    const save = screen.getByTestId('model.google_api_key.save');
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId('model.google_api_key.input'), { target: { value: ` ${SECRET} ` } });
    expect(save).toBeEnabled();
    core.listed = [...core.listed, stored('google_api_key')];
    fireEvent.click(save);
    await screen.findByTestId('model.google_api_key.saved');
    expect(core.put).toHaveBeenCalledWith(
      expect.objectContaining({ client: expect.anything() }),
      'google_api_key',
      SECRET,
    );
    expect(screen.getByTestId('model.google_api_key.input')).toHaveValue('');
    await screen.findByTestId('model.google_api_key.stored');
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it('names why a save failed and removes a record', async () => {
    core.listed = [stored('google_api_key')];
    core.put.mockRejectedValueOnce(new HubError('conflict', 409));
    page();
    await screen.findByTestId('model');
    fireEvent.change(screen.getByTestId('model.google_api_key.input'), { target: { value: SECRET } });
    fireEvent.click(screen.getByTestId('model.google_api_key.save'));
    expect(await screen.findByTestId('model.google_api_key.failed')).toHaveAttribute('data-code', 'conflict');
    fireEvent.click(screen.getByTestId('model.google_api_key.remove'));
    await screen.findByTestId('model.google_api_key.removed');
    expect(core.remove).toHaveBeenCalledWith(expect.objectContaining({ client: expect.anything() }), 'google_api_key');
  });

  it('shows a record of the second program stored here before only as removable', async () => {
    core.listed = [stored('openai_api_key'), stored('openai_subscription')];
    page();
    await screen.findByTestId('model');
    for (const kind of ['openai_api_key', 'openai_subscription']) {
      expect(screen.getByTestId(`model.${kind}.legacy`)).toHaveTextContent('version 2');
      for (const control of ['input', 'save', 'check', 'held'])
        expect(screen.queryByTestId(`model.${kind}.${control}`)).toBeNull();
    }
    await act(async () => fireEvent.click(screen.getByTestId('model.openai_subscription.remove')));
    await screen.findByTestId('model.openai_subscription.removed');
    expect(core.remove).toHaveBeenCalledWith(
      expect.objectContaining({ client: expect.anything() }),
      'openai_subscription',
    );
    expect(core.put).not.toHaveBeenCalled();
  });

  it('reports a list that cannot be read', async () => {
    core.list.mockRejectedValueOnce(new HubError('unavailable', 503));
    page();
    expect(await screen.findByTestId('model.load-failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('checks a key on the central executor', async () => {
    core.listed = [stored('google_api_key')];
    const shown = page();
    await screen.findByTestId('model');
    fireEvent.click(screen.getByTestId('model.google_api_key.check'));
    await screen.findByTestId('model.google_api_key.waiting');
    expect(core.check).toHaveBeenCalledWith(expect.objectContaining({ client: expect.anything() }), 'google_api_key');
    for (const [body, id] of [
      [{ step: 'done', valid: true }, 'model.google_api_key.result'],
      [{ step: 'done', valid: false }, 'model.google_api_key.result'],
      [{ step: 'failed', code: 'credential_missing' }, 'model.google_api_key.check-failed'],
    ] as const) {
      views.view = view(body);
      shown.again();
      await waitFor(() => expect(screen.getByTestId(id)).toBeInTheDocument());
    }
  });

  it('names a check that could not start', async () => {
    core.listed = [stored('google_api_key')];
    core.check.mockRejectedValueOnce(new HubError('conflict', 409));
    page();
    await screen.findByTestId('model');
    fireEvent.click(screen.getByTestId('model.google_api_key.check'));
    expect(await screen.findByTestId('model.google_api_key.check-failed')).toHaveAttribute('data-code', 'conflict');
  });

  it('says why the hub holds a subscription back, from its held, and removes a record stored before', async () => {
    core.listed = [stored('google_subscription')];
    page();
    await screen.findByTestId('model');
    // the contract's fixture holds back the subscription of google (owner_decision_open)
    const note = await screen.findByTestId('model.google_subscription.held');
    expect(note).toHaveAttribute('data-held', 'owner_decision_open');
    expect(note).toHaveTextContent('Awaiting owner decision');
    expect(hub.reads).toContain(`GET /v1/workgroups/${WG}`);
    expect(screen.queryByTestId('model.google_subscription.login')).toBeNull();
    await act(async () => fireEvent.click(screen.getByTestId('model.google_subscription.remove')));
    await screen.findByTestId('model.google_subscription.removed');
    expect(core.remove).toHaveBeenCalledWith(
      expect.objectContaining({ client: expect.anything() }),
      'google_subscription',
    );
    expect(core.login).not.toHaveBeenCalled();
  });

  it('names another held reason in general words, and shows no note without a reason or an organization', async () => {
    hub.workgroup = () => ({
      devices: [],
      agent_combinations: [
        { agent_program: 'antigravity-cli', provider_family: 'google', access_kind: 'subscription', held: 'paused' },
      ],
    });
    page();
    await screen.findByTestId('model');
    expect(await screen.findByTestId('model.google_subscription.held')).toHaveTextContent('not offered at the moment');
    cleanup();
    hub.reads = [];
    page(false);
    await screen.findByTestId('model');
    expect(screen.queryByTestId('model.google_subscription.held')).toBeNull();
    expect(hub.reads).toEqual([]);
    cleanup();
    // an active organization whose log is not verified yet names no workgroup either
    page('unverified');
    await screen.findByTestId('model');
    expect(hub.reads).toEqual([]);
  });
});
