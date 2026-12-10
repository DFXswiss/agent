// Files and images of a prompt (ADR-109, 06-web.md sections 4.3 and 5.2) against the real hub: two files chosen in the
// composer are listed and uploaded (sealed, chunk by chunk, committed) before the prompt names them; the chat shows the
// picture from the opened bytes (a click shows it in full size and small again) and saves the other file under its
// name. The browser half of the merged line coverage of the composer and chat parts (decision WEB-03 section 18).
import { expect } from '@playwright/test';
import { test } from '../fixtures/test.ts';
import { freshUser, sendPrompt } from '../helpers/tasks.ts';

/** A PNG of one pixel. */
const PNG = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=',
  'base64',
);

test('a prompt carries a picture and a file: shown, enlarged and saved from the chat', async ({ page, baseURL }) => {
  test.setTimeout(120_000);
  await freshUser(page, baseURL!);
  await page.getByTestId('composer.attach.input').setInputFiles([
    { name: 'shot.png', mimeType: 'image/png', buffer: PNG },
    { name: 'notes.txt', mimeType: 'text/plain', buffer: Buffer.from('release notes') },
  ]);
  const items = page.getByTestId('composer.attachments.item');
  await expect(items).toHaveCount(2);
  await expect(items).toHaveText([/^shot\.png\s*\d+ B/, /^notes\.txt\s*13 B/]);
  const uploads: string[] = [];
  page.on('request', (request) => {
    const path = new URL(request.url()).pathname;
    // the uploads only (the chat reads the picture's chunk with a GET once it shows the prompt)
    if (request.method() !== 'GET' && /\/attachments\/[^/]+\/(chunks\/\d+|commit)$/.test(path)) {
      uploads.push(`${request.method()} ${path.split('/').pop()}`);
    }
  });
  await sendPrompt(page, 'Look at these');
  // each file: its chunk, then its commit, before the prompt
  expect(uploads).toEqual(['PUT 0', 'POST commit', 'PUT 0', 'POST commit']);

  const attachments = page.getByTestId('chat.attachments');
  await expect(attachments).toHaveCount(1);
  const picture = attachments.getByTestId('chat.attachment.image');
  await expect(picture).toBeVisible();
  await expect(picture.getByRole('img', { name: 'Image shot.png' })).toHaveAttribute('src', /^data:image\/png;base64,/);
  await picture.click();
  await expect(picture).toHaveAttribute('aria-pressed', 'true');
  await picture.click();
  await expect(picture).toHaveAttribute('aria-pressed', 'false');
  const file = attachments.getByTestId('chat.attachment.file');
  await expect(file).toHaveAccessibleName('Download notes.txt');
  const download = page.waitForEvent('download');
  await file.click();
  expect((await download).suggestedFilename()).toBe('notes.txt');
});
