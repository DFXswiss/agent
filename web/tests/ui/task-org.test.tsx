// U-WEB-ui (ADR-763 §3a): the parts of a task page work in the task's org, also where the page's address names no org
// (the hosted orchestrator at `/orchestrator`) and the selected org is another one - the author of a prompt is named
// from the task's org, not from the selected one.
import { renderHook } from '@testing-library/react';
import type { ReactNode } from 'react';
import { MemoryRouter } from 'react-router-dom';
import { describe, expect, it } from 'vitest';
import { createI18n } from '../../src/core/i18n';
import { type EventEntry, putEvents } from '../../src/core/store/slices/events';
import { setActiveOrg } from '../../src/core/store/slices/session';
import { useAuthorName } from '../../src/ui/chat-items/prompt';
import { I18nProvider } from '../../src/ui/i18n';
import { AppEnvProvider } from '../../src/ui/shell/context';
import { TaskOrg, useTaskOrg } from '../../src/ui/task-org';
import { type TaskWorld, taskWorld } from '../core/tasks/world';
import { appStandIn } from './app-stand-in';

const SELECTED = '0190f000-0000-7000-8000-0000000000dd';

function profile(t: TaskWorld): EventEntry {
  return {
    org: t.org,
    scopeId: t.org,
    scopeSeq: 1,
    receivedAt: null,
    event: {},
    status: 'verified',
    code: null,
    header: { id: 'p1', ts: '2026-12-16T12:00:00.000Z', kind: 'member.profile', ref: t.ada.id, author: t.ada.id },
    body: { display_name: 'Ada' },
  } as EventEntry;
}

function wrapper(t: TaskWorld, org: string | null) {
  const app = appStandIn({ store: t.store, tasks: t.context });
  return function Wrap({ children }: { readonly children: ReactNode }) {
    return (
      <AppEnvProvider value={{ app, credentials: {} as never, origin: 'https://hub.example' }}>
        <I18nProvider value={createI18n('en')}>
          <MemoryRouter>
            <TaskOrg.Provider value={org}>{children}</TaskOrg.Provider>
          </MemoryRouter>
        </I18nProvider>
      </AppEnvProvider>
    );
  };
}

describe('the org of the shown task', () => {
  it("is the task page's org, else the fallback", async () => {
    const t = await taskWorld();
    expect(renderHook(() => useTaskOrg('fallback'), { wrapper: wrapper(t, t.org) }).result.current).toBe(t.org);
    expect(renderHook(() => useTaskOrg(undefined), { wrapper: wrapper(t, null) }).result.current).toBeUndefined();
  });

  it("names a prompt's author from the task's org while another org is selected", async () => {
    const t = await taskWorld({ member: true });
    putEvents(t.store, t.org, [profile(t)]);
    setActiveOrg(t.store, SELECTED);
    // on the orchestrator page: the task's org names the author
    const shown = renderHook(() => useAuthorName(t.ada.id), { wrapper: wrapper(t, t.org) });
    expect(shown.result.current).toBe('Ada');
    // without a task page the selected org decides, which does not know the author
    const elsewhere = renderHook(() => useAuthorName(t.ada.id), { wrapper: wrapper(t, null) });
    expect(elsewhere.result.current).toBe('Member');
  });
});
