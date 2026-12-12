// The section "Credentials" shows the model access of the families `openai` and `google` only while the hub has the
// feature `multi_agent` on (`GET /v1/config` `features`, ADR-1027); the client holds no switch of its own.
import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { PlatformConfig } from '../../src/core/config/check';
import { setConfig } from '../../src/core/store/slices/config';
import { CredentialsSection } from '../../src/ui/settings/sections/credentials';
import { credWorld } from '../core/credentials/world';
import { mount } from './chat-world';

async function shown(features: Record<string, unknown> | undefined) {
  const t = await credWorld();
  t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
  t.client.on('GET /v1/me/model-credentials', () => ({ credentials: [], executors: [] }));
  setConfig(t.store, { models: {}, defaults: {}, ...(features && { features }) } as unknown as PlatformConfig);
  mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings');
  await screen.findByTestId('credentials.section');
}

describe('the feature switch multi_agent', () => {
  it('shows the parts only while the hub has it on', async () => {
    await shown({ multi_agent: true });
    expect(await screen.findByTestId('model')).toBeInTheDocument();
  });

  it('hides them while it is off or unknown', async () => {
    await shown({ multi_agent: false });
    expect(screen.queryByTestId('model')).toBeNull();
    expect(screen.queryByTestId('model.loading')).toBeNull();
  });
});
