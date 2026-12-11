// Screenshots of "Who used how much" for the pull request (not part of the repository): the flow of
// `subscriptions.spec.ts` up to the page, then the page on a desktop (1470×923) and a phone (390×844), first with the
// real answer of the hub (one person), then with an answer of the hub extended in the browser by further people (their
// names are unknown to the test organization) to show the order and an opened detail.
import { expect, test } from '../fixtures/test.ts';
import { answer, reportQuotas } from '../helpers/credentials.ts';
import { mainSession, walk } from '../helpers/director.ts';
import { seedUsage } from '../helpers/monitoring.ts';
import { freshUser, sendPrompt, START_STEPS } from '../helpers/tasks.ts';
import { PageUser } from '../helpers/user.ts';

const DESKTOP = { width: 1470, height: 923 };
const PHONE = { width: 390, height: 844 };

test('usage page screenshots', async ({ page, baseURL }, info) => {
  test.setTimeout(240_000);
  const user = await freshUser(page, baseURL!, { poolReady: 2 });
  const api = await PageUser.open(page, user.recoveryCode);
  await page.goto('/subscriptions/access');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('claude.connect').click();
  await page.getByTestId('claude.start').click();
  await answer(user.device, [{ body: { step: 'authorize', url: 'https://claude.ai/oauth/authorize?code=true' } }]);
  await page.getByTestId('claude.code').fill('the-code#state');
  await page.getByTestId('claude.code.send').click();
  await answer(user.device, [
    {
      body: { step: 'done', email: 'seat-2@example.com' },
      final: true,
      store: { kind: 'claude_subscription', email: 'seat-2@example.com' },
    },
  ]);
  await expect(page.getByTestId('claude.connected')).toBeVisible();
  await reportQuotas(user.device, api.userId, [
    { window: 'five_hour', used_percent: 40, resets_in_s: 2 * 3600 },
    { window: 'seven_day', used_percent: 10, resets_in_s: 5 * 86400 },
  ]);
  const listed = (await api.request('GET', '/v1/me/subscriptions')) as { subscriptions: { id: string }[] };
  const subscription = listed.subscriptions[0]!.id;
  await page.goto(`/o/${user.org}`);
  await page.getByTestId('login.submit').click();
  const task = await sendPrompt(page, 'Use the subscription');
  const main = await mainSession(task);
  await walk(main.session_id, [...START_STEPS, 'working'], { intervalMs: 20 });
  await seedUsage(user.device, main.session_id, {
    input_tokens: 12_000,
    output_tokens: 800,
    cache_read_tokens: 4_000,
    cache_write_tokens: 200,
    subscription_id: subscription,
    triggered_by: api.userId,
  });
  const shoot = async (name: string, size: { width: number; height: number }) => {
    await page.setViewportSize(size);
    await page.waitForTimeout(400);
    await page.screenshot({ path: info.outputPath(`${name}.png`), fullPage: false });
    await page.screenshot({ path: info.outputPath(`${name}-full.png`), fullPage: true });
  };
  // the real answer of the hub: one person
  await page.setViewportSize(DESKTOP);
  await page.goto('/subscriptions/usage');
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subusage.people.person')).toHaveCount(1);
  await shoot('real-desktop', DESKTOP);
  await shoot('real-phone', PHONE);
  // more people: the hub's answer with further people added in the browser
  const extra = (id: string, quota: number, share: number, tokens: number, subs: number) => ({
    user_id: id,
    requests: 40,
    input_tokens: tokens,
    output_tokens: 0,
    cache_read_tokens: 0,
    cache_write_tokens: 0,
    tokens,
    sessions: subs + 2,
    quota_percent: quota,
    quota_share: share,
    token_share: share,
    subscriptions: Array.from({ length: subs }, (_, index) => ({
      subscription_id: index === 0 ? subscription : `0190f000-0000-7000-8000-00000000090${index}`,
      tokens: Math.round(tokens / subs),
      token_share: 0.4,
      estimated_percent: quota / subs,
    })),
  });
  await page.route('**/v1/me/subscriptions/usage?*', async (route) => {
    const response = await route.fetch();
    const body = (await response.json()) as Record<string, unknown> & { people: Record<string, unknown>[] };
    const mine = body.people[0]!;
    body.people = [
      extra('0190f000-0000-7000-8000-0000000000b1', 147.3, 0.42, 8_400_000, 3),
      { ...mine, quota_share: 0.32, quota_percent: 112 },
      extra('0190f000-0000-7000-8000-0000000000b2', 58.6, 0.17, 3_100_000, 2),
      extra('0190f000-0000-7000-8000-0000000000b3', 21.4, 0.06, 1_200_000, 1),
      extra('0190f000-0000-7000-8000-0000000000b4', 9.8, 0.03, 640_000, 1),
    ];
    body.people_total = { ...(body.people_total as object), people: 5, quota_percent: 349.1 };
    await route.fulfill({ response, json: body });
  });
  await page.setViewportSize(DESKTOP);
  await page.reload();
  await page.getByTestId('login.submit').click();
  await expect(page.getByTestId('subusage.people.person')).toHaveCount(5);
  await shoot('people-desktop', DESKTOP);
  await shoot('people-phone', PHONE);
  await page.setViewportSize(DESKTOP);
  await page.getByTestId('subusage.people.detail.toggle').first().click();
  await shoot('detail-desktop', DESKTOP);
  await shoot('detail-phone', PHONE);
});
