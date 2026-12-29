// Subscriptions logged in side by side (KOR-73, ADR-100) against the real hub and the device double, which announces
// `subscriptions.parallel`: on the page "Manage subscriptions" (ADR-642) the owner adds two subscriptions at once – one with its own
// mailbox and the data of a new account (automatic), one with link and code – for the organization; each is
// logged in by its own request with its own slot, and nothing is written before its login is complete: the request
// brings the mailbox, the device stores the record with the account's own address, then the page sets its use. The
// progress of each shows in its row; the automatic one meets a check for humans: the picture shows (relayed by the hub,
// never stored - ADR-100 amendment of 2026-12-12), the owner's click reaches the device
// as a follow-up, the check passes and the login ends; the other one is given up to the relay ("sign in myself"), names
// the reason and ends with the pasted code. No mailbox password reaches the page. A batch with one subscription of each
// provider logs both in by link and code, each stored under the ID its login named.
import { expect, test } from '../fixtures/test.ts';
import { answer, answerOpen, verifySteps } from '../helpers/credentials.ts';
import { freshUser } from '../helpers/tasks.ts';

const PASSWORD = 'mailbox-password-of-the-suite';
// a 1×1 JPEG
const JPEG =
  '/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0aHBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/wAALCAABAAEBAREA/8QAFAABAAAAAAAAAAAAAAAAAAAACf/EABQQAQAAAAAAAAAAAAAAAAAAAAD/2gAIAQEAAD8AKp//2Q==';
/** What a current runner announces for the second program's login, beside what the double announces for the first one:
 *  the login, its options, and a person's subscriptions of it by their ID. */
const SECOND_PROGRAM = ['login.program', 'login.program_options', 'model.program_personal'];

interface LoginBody {
  readonly mode: string;
  readonly subscription_id: string;
  readonly extended?: boolean;
  readonly account?: { readonly name: string; readonly consents?: readonly string[] };
  readonly mailbox?: unknown;
}

const mailboxOf = (address: string) => ({
  imap_host: 'imap.example.com',
  imap_port: 993,
  imap_user: address,
  imap_password: PASSWORD,
  email: address,
});

test('two subscriptions log in side by side with progress, a check for humans and the relay', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!);
  // the forms to add subscriptions are on the page "Manage subscriptions" (ADR-642)
  await page.goto('/subscriptions/manage');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('submanage.add-several').click();
  await page.getByTestId('subbatch.entry.0.name').fill('Seat one');
  await page.getByTestId('subbatch.entry.0.automatic').check();
  await page.getByTestId('subbatch.entry.0.email').fill('seat-1@example.com');
  await page.getByTestId('subbatch.entry.0.mailbox.host').fill('imap.example.com');
  await page.getByTestId('subbatch.entry.0.mailbox.user').fill('seat-1@example.com');
  await page.getByTestId('subbatch.entry.0.mailbox.password').fill(PASSWORD);
  await page.getByTestId('subbatch.entry.0.mailbox.email').fill('seat-1@example.com');
  await page.getByTestId('subbatch.entry.0.account.on').check();
  await page.getByTestId('subbatch.entry.0.account.name').fill('Ada Example');
  await expect(page.getByTestId('subbatch.entry.0.account.consent.terms')).not.toBeChecked();
  await page.getByTestId('subbatch.entry.0.account.consent.terms').check();
  await page.getByTestId('subbatch.entry.1.name').fill('Seat two');
  // a login by link and code asks for no address: the record names the one its account has
  await expect(page.getByTestId('subbatch.entry.1.email')).toHaveCount(0);
  await page.getByTestId(`subbatch.orgs.${user.org}`).check();
  await page.getByTestId('subbatch.start').click();
  const progress = page.getByTestId('subbatch.progress');
  await expect(progress).toBeVisible();

  // both logins are open at the hub at once; the device double answers each by its request (the page opens them one
  // after the other: each is answered once it reached the hub)
  const first = await answerOpen(user.device, [{ body: { step: 'progress', stage: 'browser_started' } }]);
  const second = await answerOpen(user.device, [{ body: { step: 'progress', stage: 'browser_started' } }], {
    skip: [first.request_id],
  });
  const [auto, manual] = (first.body as LoginBody).mode === 'automatic' ? [first, second] : [second, first];
  const autoBody = auto.body as LoginBody;
  const manualBody = manual.body as LoginBody;
  expect(autoBody).toMatchObject({ extended: true, account: { name: 'Ada Example', consents: ['terms'] } });
  // the mailbox reaches the device alone, sealed with its login
  expect(autoBody.mailbox).toEqual(mailboxOf('seat-1@example.com'));
  expect(manualBody).toMatchObject({ mode: 'manual', extended: true });
  expect(manualBody).not.toHaveProperty('mailbox');
  const autoRow = page.getByTestId(`subbatch.row.${autoBody.subscription_id}`);
  const manualRow = page.getByTestId(`subbatch.row.${manualBody.subscription_id}`);
  await expect(autoRow.getByTestId('claude.progress')).toHaveAttribute('data-stage', 'browser_started');
  await expect(manualRow.getByTestId('claude.progress')).toHaveAttribute('data-stage', 'browser_started');

  // the check for humans: picture (relayed by the hub, never stored), the owner's click as a follow-up, passed, done
  await answer(user.device, verifySteps(1, { width: 1, height: 1, data: JPEG }), { request_id: auto.request_id });
  await expect(autoRow.getByTestId('claude.verify')).toHaveAttribute('data-frame', '1');
  await expect(autoRow.getByTestId('claude.verify.picture')).toBeVisible();
  const clickPosted = page.waitForResponse(
    (response) => response.url().endsWith('/v1/device-requests') && response.request().method() === 'POST',
  );
  await autoRow.getByTestId('claude.verify.picture').click();
  await clickPosted;
  await expect(autoRow.getByTestId('claude.verify.clicked')).toBeVisible();
  const click = await answer(user.device, [], { skip: [auto.request_id, manual.request_id] });
  expect(click.body).toMatchObject({ click: { x: expect.any(Number), y: expect.any(Number) } });
  await answer(
    user.device,
    [
      { body: { step: 'progress', stage: 'verified' } },
      {
        body: { step: 'done', email: 'seat-1@example.com' },
        final: true,
        store: { kind: 'claude_subscription', email: 'seat-1@example.com' },
      },
    ],
    { request_id: auto.request_id },
  );
  await expect(autoRow.getByTestId('subbatch.done')).toBeVisible();

  // the other one: given up to the relay, with the reason, then link and code
  await answer(user.device, verifySteps(1, { width: 1, height: 1, data: JPEG }), { request_id: manual.request_id });
  const relayPosted = page.waitForResponse(
    (response) => response.url().endsWith('/v1/device-requests') && response.request().method() === 'POST',
  );
  await manualRow.getByTestId('claude.verify.relay').click();
  await relayPosted;
  const relay = await answer(user.device, [], { skip: [manual.request_id, click.request_id] });
  expect(relay.body).toEqual({ relay: true });
  await answer(
    user.device,
    [
      {
        body: {
          step: 'authorize',
          url: 'https://claude.ai/oauth/authorize?code=true',
          automation: 'failed',
          reason: 'human_check',
        },
      },
    ],
    { request_id: manual.request_id },
  );
  await expect(manualRow.getByTestId('claude.automation-reason')).toHaveAttribute('data-reason', 'human_check');
  await manualRow.getByTestId('claude.code').fill('the-code#state');
  await manualRow.getByTestId('claude.code.send').click();
  await expect(manualRow.getByTestId('claude.code.send')).toHaveText('Code sent');
  // the code is the newest open request now (the relay stays open until the chain's final answer)
  const code = await answer(user.device, [
    {
      body: { step: 'done' },
      final: true,
      store: {
        kind: 'claude_subscription',
        email: 'seat-2@example.com',
        subscription_id: manualBody.subscription_id,
      },
    },
  ]);
  expect(code.body).toEqual({ code: 'the-code#state' });
  await expect(manualRow.getByTestId('subbatch.done')).toBeVisible();
  expect(await page.content()).not.toContain(PASSWORD);
  await page.getByTestId('subbatch.close').click();
  // the overview counts both - in its link to the list and in its categories -, and the list holds each once
  await page.getByTestId('shell.subnav.subscriptions').click();
  await expect(page.getByTestId('subscriptions.all.link')).toHaveText('Show all 2 subscriptions');
  await expect(page.getByTestId('subscriptions.account')).toHaveCount(0);
  await expect
    .poll(async () =>
      (await page.getByTestId('subscriptions.section.total').allTextContents()).reduce(
        (sum, text) => sum + Number(/\d+/.exec(text)![0]),
        0,
      ),
    )
    .toBe(2);
  await page.getByTestId('subscriptions.all.link').click();
  await expect(page.getByTestId('subscriptions.account')).toHaveCount(2);
});

test('one subscription of each provider logs in side by side by link and code, each stored as its own', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!, { features: SECOND_PROGRAM });
  await page.goto('/subscriptions/manage');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('submanage.add-several').click();
  await page.getByTestId('subbatch.entry.0.program.claude').check();
  await page.getByTestId('subbatch.entry.0.name').fill('Seat four');
  await page.getByTestId('subbatch.entry.1.program.openai').check();
  await page.getByTestId('subbatch.entry.1.name').fill('Seat five');
  await page.getByTestId(`subbatch.orgs.${user.org}`).check();
  await page.getByTestId('subbatch.start').click();

  // each login is a request of its own that names its subscription
  const one = await answerOpen(user.device, [{ body: { step: 'progress', stage: 'browser_started' } }]);
  const two = await answerOpen(user.device, [{ body: { step: 'progress', stage: 'browser_started' } }], {
    skip: [one.request_id],
  });
  const [first, second] = one.kind === 'claude.login' ? [one, two] : [two, one];
  expect([first.kind, second.kind]).toEqual(['claude.login', 'program.login']);
  expect(first.body).toMatchObject({ mode: 'manual', extended: true });
  expect(second.body).toMatchObject({ kind: 'openai_subscription', mode: 'manual', extended: true });
  const firstId = (first.body as LoginBody).subscription_id;
  const secondId = (second.body as LoginBody).subscription_id;
  expect(firstId).not.toBe(secondId);
  const firstRow = page.getByTestId(`subbatch.row.${firstId}`);
  const secondRow = page.getByTestId(`subbatch.row.${secondId}`);
  await expect(firstRow.getByTestId('claude.progress')).toHaveAttribute('data-stage', 'browser_started');
  await expect(secondRow.getByTestId('openai-login.progress')).toHaveAttribute('data-stage', 'browser_started');

  // the first program: the code of its page goes back as a follow-up, which names no subscription itself
  await answer(user.device, [{ body: { step: 'authorize', url: 'https://claude.ai/oauth/authorize?code=true' } }], {
    request_id: first.request_id,
  });
  await firstRow.getByTestId('claude.code').fill('the-code#state');
  await firstRow.getByTestId('claude.code.send').click();
  await expect(firstRow.getByTestId('claude.code.send')).toHaveText('Code sent');
  const code = await answer(
    user.device,
    [
      {
        body: { step: 'done' },
        final: true,
        store: { kind: 'claude_subscription', email: 'seat-4@example.com', subscription_id: firstId },
      },
    ],
    { skip: [second.request_id] },
  );
  expect(code.body).toEqual({ code: 'the-code#state' });
  // the use is set in the record of this very ID: the row is done only when the device stored it there
  await expect(firstRow.getByTestId('subbatch.done')).toBeVisible();

  // the second program: its code is shown here and entered on its page, so its own request ends the login
  await answer(
    user.device,
    [{ body: { step: 'authorize', url: 'https://auth.example.com/codex/device', user_code: 'ABCD-1234' } }],
    { request_id: second.request_id },
  );
  await expect(secondRow.getByTestId('openai-login.code')).toHaveText('ABCD-1234');
  await answer(
    user.device,
    [
      {
        body: { step: 'done', email: 'seat-5@example.com' },
        final: true,
        store: { kind: 'openai_subscription', email: 'seat-5@example.com' },
      },
    ],
    { request_id: second.request_id },
  );
  await expect(secondRow.getByTestId('subbatch.done')).toBeVisible();
  await page.getByTestId('subbatch.close').click();

  // the list holds one subscription of each provider
  await page.getByTestId('shell.subnav.subscriptions').click();
  await page.getByTestId('subscriptions.all.link').click();
  const providers = page.getByTestId('subscriptions.account.provider');
  await expect(providers).toHaveCount(2);
  const listed = await providers.evaluateAll((items) => items.map((item) => item.getAttribute('data-provider')));
  expect(listed.sort()).toEqual(['claude', 'openai']);
});

test('one subscription of a new account is logged in automatically with its own mailbox, then gets its use', async ({
  page,
  baseURL,
}) => {
  const user = await freshUser(page, baseURL!);
  await page.goto('/subscriptions/manage');
  await page.getByTestId('login.submit').click();
  await page.getByTestId('submanage.add').click();
  await page.getByTestId('subadd.name').fill('Seat three');
  await page.getByTestId('subadd.note').fill('for the reviews');
  await page.getByTestId('subadd.automatic').check();
  await page.getByTestId('subadd.email').fill('seat-3@example.com');
  await page.getByTestId('subadd.mailbox.host').fill('imap.example.com');
  await page.getByTestId('subadd.mailbox.user').fill('seat-3@example.com');
  await page.getByTestId('subadd.mailbox.password').fill(PASSWORD);
  await expect(page.getByTestId('subadd.start')).toBeDisabled(); // the mailbox is not complete yet
  await page.getByTestId('subadd.mailbox.email').fill('seat-3@example.com');
  await page.getByTestId('subadd.account.on').check();
  await expect(page.getByTestId('subadd.start')).toBeDisabled(); // the account has no name yet
  await page.getByTestId('subadd.account.name').fill('Grace Example');
  await page.getByTestId('subadd.account.birth').fill('1990-04-01');
  await page.getByTestId('subadd.account.consent.terms').check();
  await page.getByTestId('subadd.account.consent.age').check();
  await page.getByTestId(`subadd.orgs.${user.org}`).check();
  const posted = page.waitForResponse(
    (response) => response.url().endsWith('/v1/device-requests') && response.request().method() === 'POST',
  );
  await page.getByTestId('subadd.start').click();
  await posted;
  const started = await answer(user.device, [{ body: { step: 'progress', stage: 'registered' } }]);
  expect(started.body).toMatchObject({
    mode: 'automatic',
    extended: true,
    email: 'seat-3@example.com',
    account: { name: 'Grace Example', birth_date: '1990-04-01', consents: ['terms', 'age'] },
    mailbox: mailboxOf('seat-3@example.com'),
  });
  await expect(page.getByTestId('claude.progress')).toHaveAttribute('data-stage', 'registered');
  await answer(
    user.device,
    [
      {
        body: { step: 'done', email: 'seat-3@example.com' },
        final: true,
        store: { kind: 'claude_subscription', email: 'seat-3@example.com' },
      },
    ],
    { request_id: started.request_id },
  );
  // the use is set in the record of the login: the form closes once it is
  await expect(page.getByTestId('submanage.add')).toBeVisible();
  // its use names an organization: it counts in DFX Workspace and is listed once
  await page.getByTestId('shell.subnav.subscriptions').click();
  await expect(page.getByTestId('subscriptions.section')).toHaveAttribute('data-category', 'workspace');
  await page.getByTestId('subscriptions.all.link').click();
  await expect(page.getByTestId('subscriptions.account')).toHaveCount(1);
  expect(await page.content()).not.toContain(PASSWORD);
});
