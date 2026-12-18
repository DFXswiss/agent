// agent-resources: cpus=8
// Playwright configuration of the proof screenshots (shots.spec.ts): Chromium, one worker, no global setup - the hub
// is started and seeded by shots/hub.sh before the run, the prototype is opened from disk.
import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: '.',
  testMatch: 'shots.spec.ts',
  workers: 1,
  retries: 0,
  reporter: 'line',
  timeout: 4 * 60 * 60_000,
  use: {
    browserName: 'chromium',
    locale: 'en-GB',
    timezoneId: 'Europe/Zurich',
    launchOptions: { args: ['--font-render-hinting=none', '--allow-file-access-from-files'] },
  },
});
