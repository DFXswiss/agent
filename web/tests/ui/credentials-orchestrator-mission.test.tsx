// U-WEB-credentials-orchestrator-mission: the settings section "Credentials" lists the documents every orchestrator of
// the user shares (written by the agent tool's `mission`) with their size, never with their content, and offers to
// delete them like every record.
import { screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { HubError } from '../../src/core/net/signedFetch';
import { CredentialsSection } from '../../src/ui/settings/sections/credentials';
import { credWorld, seed } from '../core/credentials/world';
import { mount } from './chat-world';

const DOCUMENTS = [
  ['orchestrator_mission', { text: 'words of the mission' }, '20 characters'],
  ['orchestrator_repositories', { repositories: ['example-org/hidden-repo', 'example-org/b'] }, 'Entries: 2'],
  [
    'orchestrator_instructions',
    { instructions: [{ text: 'words of an instruction', date: '2026-12-01' }] },
    'Entries: 1',
  ],
  ['orchestrator_state', { text: 'abc' }, '3 characters'],
] as const;

describe('credentials list', () => {
  it('lists the shared mission of the orchestrators with its size, without its content', async () => {
    const t = await credWorld();
    t.client.on('GET /v1/me/devices', () => ({ devices: [] }));
    for (const [kind, body] of DOCUMENTS) {
      t.client.on(`GET /v1/me/credentials/${kind}`, () => {
        const found = t.hub.records.get(kind);
        if (found === undefined) throw new HubError('not_found', 404);
        return { record: found.record };
      });
      await seed(t, kind, body);
    }
    mount(t, [{ path: '/settings', element: <CredentialsSection /> }], '/settings');
    for (const [kind, , text] of DOCUMENTS) {
      expect(await screen.findByTestId(`credentials.item.${kind}.detail`)).toHaveTextContent(text);
      expect(screen.getByTestId(`credentials.item.${kind}.delete`)).toBeInTheDocument();
    }
    for (const hidden of ['words of the mission', 'hidden-repo', 'words of an instruction']) {
      expect(document.body.innerHTML).not.toContain(hidden);
    }
  });
});
