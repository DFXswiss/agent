// U-WEB-ui-subscriptions (ADR-1892): "My subscriptions" of an active admin of an organization. The section of the
// organization lists its subscription that waits for an admin's check for humans with its name and need and the note of
// a key whose rotation is due; "Log in now" sends the login naming the organization to the device of its key, the
// picture of the check is shown, and the admin's click goes to that device naming the organization again. A plain
// member sees no section.
import { cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { OrgSubscriptions } from '../../src/ui/subscriptions/OrgSubscriptions';
import { orgDevices, orgWorld } from '../core/credentials/org-hub';
import { A } from '../core/credentials/sub-hub';
import { TS } from '../core/log/world';
import { mount } from './chat-world';
import { device } from './device-requests';

const IMAGE = { width: 960, height: 600, data: '/9j/4AAQSkZJRgABAQ==' };
const PAGE = [{ path: '/subscriptions', element: <OrgSubscriptions now={Date.parse(TS)} limit={10} /> }];

afterEach(cleanup);

describe('the subscriptions of an organization on My subscriptions (ADR-1892)', () => {
  it('lists the waiting one to an admin, logs it in and sends the click into its check to the device of the key', async () => {
    const { t } = await orgWorld();
    const d = device(t);
    orgDevices(t, t.device.id);
    mount(t, PAGE, '/subscriptions');
    const row = await screen.findByTestId('orgsubs.row');
    expect(row).toHaveAttribute('data-key', A);
    expect(within(row).getByTestId('orgsubs.row.name')).toHaveTextContent('Tessa');
    expect(within(row).getByTestId('orgsubs.row.need')).toHaveAttribute('data-blocker', 'human_check');
    expect(screen.getAllByTestId('orgsubs.row')).toHaveLength(1);
    expect(screen.getByTestId('orgsubs.rotation')).toHaveTextContent(`subscriptions org-rotate --org ${t.org}`);
    fireEvent.click(within(row).getByTestId('orgsubs.row.login'));
    await waitFor(() => expect(d.sent).toHaveLength(1));
    expect(await d.opened(0)).toEqual({ mode: 'automatic', subscription_id: A, extended: true, owner: t.org });
    expect(d.sent[0]!.posted).toMatchObject({ slot: A, org_id: t.org });
    await d.verify(0, 1, IMAGE);
    const picture = await screen.findByTestId('claude.verify.picture');
    picture.getBoundingClientRect = () => ({ left: 10, top: 20, width: 200, height: 100 }) as DOMRect;
    fireEvent.click(picture, { clientX: 60, clientY: 70, detail: 1 });
    expect(await screen.findByTestId('claude.verify.clicked')).toBeVisible();
    expect(await d.opened(1)).toEqual({ click: { x: 0.25, y: 0.5 }, owner: t.org });
    expect(d.sent[1]!.posted).toMatchObject({ org_id: t.org });
  });

  it('shows a plain member nothing of it', async () => {
    const { t } = await orgWorld({ member: true });
    mount(t, PAGE, '/subscriptions');
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(screen.queryByTestId('orgsubs')).toBeNull();
    expect(t.client.of(`GET /v1/orgs/${t.org}/subscriptions`)).toHaveLength(0);
  });
});
