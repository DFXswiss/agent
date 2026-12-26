// node shots.mjs [picture ...]: every picture at three sizes, light and dark, the symbol closed and open (README.md).
import { chromium } from 'playwright-core';
const SIZES = [[390, 844], [820, 1180], [1470, 923]];
// `scene` of entry.tsx, `click`: what opens the place (test IDs in order), `wait`: what is there when it can be
// pictured, `info`: the symbol; a picture without one shows only what stays visible
const PICTURES = {
  topics: { scene: 'topics', info: 'topics.info' },
  types: { scene: 'types', info: 'workconfig.types.info' },
  'type-edit': { scene: 'types', click: ['workconfig.type.menu.more', 'workconfig.type.edit'], wait: 'workconfig.type.level-fixed' },
  resolutions: { scene: 'resolutions', info: 'workconfig.resolutions.info' },
  automation: { scene: 'automation', info: 'automation.org.info' },
  'topic-automation': { scene: 'topic-automation', info: 'automation.topic.info' },
  rule: { scene: 'rule', info: 'automation.runs.info' },
  'topic-key': { scene: 'topic-settings', info: 'topicconfig.key.info' },
  'topic-types': { scene: 'topic-settings', info: 'topicconfig.types.info' },
  'topic-default-board': { scene: 'topic-settings', info: 'topicconfig.boards.info' },
  'topic-key-dialog': { scene: 'topic-settings', click: ['topicconfig.key.edit'], info: 'topicconfig.key.prefix.info' },
  'topic-boards': { scene: 'topic-boards', wait: 'topicconfig.boards.elsewhere' },
  'board-new': { scene: 'topic-boards', click: ['topicconfig.boards.add'], info: 'topicconfig.board.start' },
  'board-scrum': { scene: 'topic-scrum', click: ['topicconfig.board.menu.more', 'topicconfig.board.edit'], wait: 'topicconfig.board.scrum' },
  'board-columns': { scene: 'topic-boards', click: ['topicconfig.board.menu.more', 'topicconfig.board.columns'], wait: 'topicconfig.columns.dialog' },
  'board-filters': { scene: 'topic-boards', click: ['topicconfig.board.menu.more', 'topicconfig.board.filters'], info: 'topicconfig.filters.intro' },
  'backlog-kanban': { scene: 'backlog-kanban', info: 'backlog.kanban.info' },
  'sprint-create': { scene: 'backlog', click: ['backlog.create'], info: 'backlog.create.name.info' },
  'sprint-start': { scene: 'backlog', click: ['backlog.sprint.start'], info: 'backlog.start.utc' },
  timeline: { scene: 'timeline', wait: 'timeline.empty' },
  tasks: { scene: 'tasks', info: 'tasks.overview.info' },
  'tasks-people': { scene: 'tasks-people', wait: 'tasks.groups' },
  capture: { scene: 'capture', click: ['work.create'], info: 'tickets.capture.info' },
  'capture-points': { scene: 'capture', click: ['work.create'], info: 'tickets.capture.points.info' },
  fields: { scene: 'fields', info: 'fields.info' },
  'task-start': { scene: 'task-start', click: ['task.start.open'], info: 'task.start.info' },
  'task-automation': { scene: 'task-automation', click: ['task.automation.offer.start'], info: 'task.automation.offer.info' },
  'task-sprint': { scene: 'task-sprint', click: ['task.sprint.change'], info: 'task.sprint.points.info' },
  'task-estimate': { scene: 'task-time', click: ['task.time.estimate.open'], info: 'task.time.estimate.info' },
  'task-log': { scene: 'task-time', click: ['task.time.log.open'], info: 'task.time.log.form.info' },
  'task-children': { scene: 'task-children', wait: 'task.children.empty' },
  'org-rename': { scene: 'workgroups', click: ['workgroups.org-rename.open'], info: 'workgroups.org-rename.info' },
  placement: { scene: 'workgroups', click: ['row:workgroups.item.menu.more', 'workgroups.placement.open'], info: 'workgroups.placement.info' },
  'placement-test': { scene: 'workgroups', click: ['row:workgroups.item.menu.more', 'workgroups.placement.open'], info: 'workgroups.placement.vm_per_task.info' },
  'vm-switch': { scene: 'workgroups', click: ['row:workgroups.item.menu.more', 'workgroups.vm-switch.open'], info: 'workgroups.vm-switch.dialog.info' },
  'workgroup-create': { scene: 'workgroups', click: ['workgroups.create.open'], wait: 'workgroups.create' },
  // the table of the workgroups leaves this column out at 390 and 820
  'vm-held': { scene: 'workgroups-held', wait: 'workgroups.vm-switch.hold', from: 1470 },
  'member-name': { scene: 'members', click: ['[data-testid="members.item"]:has([data-source="admin"]) [data-testid="members.item.menu.more"]', 'members.item.give-name'], wait: 'members.name' },
  notifications: { scene: 'notifications', wait: 'settings.work-notifications.due.switch' },
  'milestone-new': { scene: 'milestone-new', info: 'milestone.form.time.info' },
  milestone: { scene: 'milestone', wait: 'milestone.summary' },
  'milestone-cancel': { scene: 'milestone', click: ['milestone.cancel.open'], wait: 'milestone.cancel.dialog' },
};
const only = process.argv.slice(2);
const b = await chromium.launch({ executablePath: '/usr/local/bin/chromium', args: ['--no-sandbox'] });
let bad = 0;
const sideways = (p) => p.evaluate(() => document.documentElement.scrollWidth > innerWidth);
/** The first element of `id` (a test ID or a selector); `row:` takes it in the row of the workgroup that has a device. */
const at = (p, id) => (id.startsWith('[') ? p.locator(id).first() : id.startsWith('row:') ? p.getByTestId('workgroups.item').nth(1).getByTestId(id.slice(4)) : p.getByTestId(id).first());
for (const [name, s] of Object.entries(PICTURES)) {
  if (only.length > 0 && !only.includes(name)) continue;
  for (const [w, h] of SIZES) for (const theme of ['light', 'dark']) {
    if (w < (s.from ?? 0)) continue;
    const p = await b.newPage({ viewport: { width: w, height: h }, colorScheme: theme });
    p.setDefaultTimeout(15000);
    const errors = [];
    p.on('pageerror', (e) => errors.push(e.message.slice(0, 200)));
    const notes = [];
    try {
      await p.goto(`http://127.0.0.1:5199/?scene=${s.scene}&theme=${theme}`);
      await p.waitForFunction(() => window.ready === true, undefined, { timeout: 60000 });
      await p.waitForTimeout(400);
      for (const id of s.click ?? []) { await at(p, id).click(); await p.waitForTimeout(150); }
      const place = at(p, s.info ?? s.wait);
      await place.waitFor();
      await p.waitForTimeout(300);
      if (s.click || s.info) await place.scrollIntoViewIfNeeded();
      await p.screenshot({ path: `out/${name}-${w}-${theme}-closed.png`, fullPage: !s.click });
      if (await sideways(p)) notes.push('SCROLLS SIDEWAYS');
      if (s.info) {
        await place.click();
        await p.getByTestId(`${s.info}.text`).waitFor();
        await p.waitForTimeout(250);
        await p.screenshot({ path: `out/${name}-${w}-${theme}-open.png` });
        if (await sideways(p)) notes.push('SCROLLS SIDEWAYS OPEN');
        await p.keyboard.press('Escape');
        await p.waitForTimeout(100);
        if ((await p.getByTestId(`${s.info}.sheet`).count()) !== 0) notes.push('STAYS OPEN');
        if (!(await place.isVisible())) notes.push('ESCAPE CLOSED THE DIALOG TOO');
        if (!(await place.evaluate((node) => document.activeElement === node))) notes.push('FOCUS LOST');
      }
    } catch (e) { notes.push(`FAIL ${e.message.slice(0, 300)}`); }
    if (notes.length + errors.length > 0) bad += 1;
    console.log(name, w, theme, notes.length === 0 ? 'ok' : notes.join('; '), errors.join(' | '));
    await p.close();
  }
}
await b.close();
console.log('DONE', bad, 'with a note');
