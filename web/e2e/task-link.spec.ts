// The link of a task against the real hub: the `url` the agent tool gives for a task (`agent_platform.weblinks`) is
// `<origin>/o/<org>/t/<task>`. Signed in it opens the task; opened without an unlocked identity it leads through the
// sign-in and back to the task, not to the start page; a person outside the organization gets the page "not found" of
// the shell, which does not tell whether the organization exists (ADR-2813), and in an organization of their own the
// task's plain "Not available" page (not found and forbidden alike, 06-web.md section 12.6), never a blank page or the
// start page.
import { expect, test } from './fixtures/test.ts';
import { addAuthenticator } from './helpers/authenticator.ts';
import { navigateInApp, onboard } from './helpers/onboard.ts';
import { PageUser } from './helpers/user.ts';

const TITLE = 'Check the release notes';
/** The task page's heading: the suite's hub has work management on, so the handle `#1` of the organization's first
 *  task stands before its title (no topic with keys; 06-web.md section 12.3a, "The part that names a task"; WM-06). */
const HEADING = `#1 ${TITLE}`;

test('a task link opens the task, leads through the sign-in to it and says plainly when it cannot be read', async ({
  page,
  baseURL,
  newContext,
}) => {
  test.setTimeout(180_000);
  const origin = baseURL!;
  await addAuthenticator(page);
  const ada = await onboard(page, { origin });
  const user = await PageUser.open(page, ada.recoveryCode);
  const wg = (await user.log(ada.org)).state.defaultWg;
  const [task] = await user.captureTasks(ada.org, wg, [TITLE]);
  const link = `/o/${ada.org}/t/${task}`;

  // signed in: the link opens the task
  await navigateInApp(page, link);
  await expect(page.getByTestId('task.title')).toHaveText(HEADING);
  await expect(page.getByTestId('task.key')).toHaveText('#1');
  await expect(page.getByTestId('task.key')).toHaveAttribute('data-kind', 'handle');

  // the link opened anew (a new load needs the passkey again): the sign-in, then the task itself
  await page.goto(`${origin}${link}`);
  await expect(page).toHaveURL(`${origin}/login?next=${encodeURIComponent(link)}`);
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(`${origin}${link}`);
  await expect(page.getByTestId('task.title')).toHaveText(HEADING);

  // signed out: the same way through the sign-in back to the task
  await page.getByTestId('shell.settings').click();
  await page.getByTestId('shell.account.profile').click();
  await page.getByTestId('settings.sign-out').click();
  await expect(page).toHaveURL(/\/login$/);
  await page.goto(`${origin}${link}`);
  await expect(page).toHaveURL(`${origin}/login?next=${encodeURIComponent(link)}`);
  await page.getByTestId('login.submit').click();
  await expect(page).toHaveURL(`${origin}${link}`);
  await expect(page.getByTestId('task.title')).toHaveText(HEADING);

  // another person, signed in, who is not in the organization: the page says "not found", and the address stays
  const other = await (await newContext()).newPage();
  await addAuthenticator(other);
  const bob = await onboard(other, { origin, name: 'Bob Builder' });
  await navigateInApp(other, link);
  await expect(other.getByTestId('notfound.title')).toHaveText('Page not found');
  await expect(other.getByTestId('task.title')).toHaveCount(0);
  await expect(other).toHaveURL(`${origin}${link}`);

  // the same task below an organization of their own: the hub refuses it, and the task's own page says so
  const own = `/o/${bob.org}/t/${task}`;
  await navigateInApp(other, own);
  const refused = other.getByTestId('task.error');
  await expect(refused.getByTestId('not-available.title')).toHaveText('Not available');
  await expect(other.getByTestId('task.title')).toHaveCount(0);
  await expect(other).toHaveURL(`${origin}${own}`);
});
