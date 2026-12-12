// The parts of the families `openai` and `google` on the page "Model access" (ADR-1027): what the hub holds is shown
// (never a key), a key is saved, replaced and removed, and the check runs on the central executor; the subscription
// logins await the owner's decision (no login offered) - the core of `core/credentials/central.ts` is replaced by
// doubles here; it has its own tests.
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { HubError } from '../../src/core/net/signedFetch';
import type { RequestView } from '../../src/core/requests/client';
import { I18nProvider } from '../../src/ui/i18n';
import { AppEnvProvider } from '../../src/ui/shell/context';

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

/** The section; `again` renders it once more with the same app (the double's next request view shows). */
function page() {
  const app = { store: {}, tasks: {} };
  const i18n = createI18n('en');
  const tree = () => (
    <AppEnvProvider value={{ app: app as never, credentials: {} as never, origin: 'https://hub.example' }}>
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
});

describe('model access of the families openai and google', () => {
  it('shows four parts with what the hub holds and saves a key without showing it again', async () => {
    core.listed = [stored('openai_api_key'), stored('google_subscription', false)];
    page();
    expect(screen.getByTestId('model.loading')).toBeInTheDocument();
    await screen.findByTestId('model');
    expect(screen.getByTestId('model.openai_api_key.stored')).toHaveAttribute('data-usable', 'true');
    expect(screen.getByTestId('model.google_subscription.stored')).toHaveAttribute('data-usable', 'false');
    expect(screen.getByTestId('model.google_api_key.none')).toBeInTheDocument();
    expect(screen.getByTestId('model.openai_subscription.none')).toBeInTheDocument();
    const save = screen.getByTestId('model.google_api_key.save');
    expect(save).toBeDisabled();
    fireEvent.change(screen.getByTestId('model.google_api_key.input'), { target: { value: ` ${SECRET} ` } });
    expect(save).toBeEnabled();
    core.listed = [...core.listed, stored('google_api_key')];
    fireEvent.click(save);
    await screen.findByTestId('model.google_api_key.saved');
    expect(core.put).toHaveBeenCalledWith({}, 'google_api_key', SECRET);
    expect(screen.getByTestId('model.google_api_key.input')).toHaveValue('');
    await screen.findByTestId('model.google_api_key.stored');
    expect(document.body.innerHTML).not.toContain(SECRET);
  });

  it('names why a save failed and removes a record', async () => {
    core.listed = [stored('openai_api_key')];
    core.put.mockRejectedValueOnce(new HubError('conflict', 409));
    page();
    await screen.findByTestId('model');
    fireEvent.change(screen.getByTestId('model.openai_api_key.input'), { target: { value: SECRET } });
    fireEvent.click(screen.getByTestId('model.openai_api_key.save'));
    expect(await screen.findByTestId('model.openai_api_key.failed')).toHaveAttribute('data-code', 'conflict');
    fireEvent.click(screen.getByTestId('model.openai_api_key.remove'));
    await screen.findByTestId('model.openai_api_key.removed');
    expect(core.remove).toHaveBeenCalledWith({}, 'openai_api_key');
  });

  it('reports a list that cannot be read', async () => {
    core.list.mockRejectedValueOnce(new HubError('unavailable', 503));
    page();
    expect(await screen.findByTestId('model.load-failed')).toHaveAttribute('data-code', 'unavailable');
  });

  it('checks a key on the central executor', async () => {
    core.listed = [stored('openai_api_key')];
    const shown = page();
    await screen.findByTestId('model');
    fireEvent.click(screen.getByTestId('model.openai_api_key.check'));
    await screen.findByTestId('model.openai_api_key.waiting');
    expect(core.check).toHaveBeenCalledWith({}, 'openai_api_key');
    for (const [body, id] of [
      [{ step: 'done', valid: true }, 'model.openai_api_key.result'],
      [{ step: 'done', valid: false }, 'model.openai_api_key.result'],
      [{ step: 'failed', code: 'credential_missing' }, 'model.openai_api_key.check-failed'],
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

  it('offers no subscription login while the owner decision is open, and removes a record stored before', async () => {
    core.listed = [stored('openai_subscription')];
    page();
    await screen.findByTestId('model');
    for (const kind of ['openai_subscription', 'google_subscription']) {
      expect(screen.queryByTestId(`model.${kind}.login`)).toBeNull();
      expect(screen.getByTestId(`model.${kind}.awaiting`)).toHaveTextContent('Awaiting owner decision');
    }
    expect(screen.queryByTestId('model.google_subscription.remove')).toBeNull();
    await act(async () => fireEvent.click(screen.getByTestId('model.openai_subscription.remove')));
    await screen.findByTestId('model.openai_subscription.removed');
    expect(core.remove).toHaveBeenCalledWith({}, 'openai_subscription');
    expect(core.login).not.toHaveBeenCalled();
  });
});
