// U-WEB-calm-info (ADR-796 C6, REVIEW.md "Calm pages": nothing a page had is removed): the explanation that stood as a
// sentence under a heading, field or control stays reachable behind the (i) beside it (`calm/Info.tsx`). The (i) is
// a named button that opens the explanation in a sheet and closes it again; inside a dialog, Escape closes only the
// explanation. Every restored text is wired to the (i) of its place and opens there, in English and German.
import '../../../src/core/i18n/lazy/analysis';
import '../../../src/core/i18n/lazy/automation';
import '../../../src/core/i18n/lazy/backlog';
import '../../../src/core/i18n/lazy/ci';
import '../../../src/core/i18n/lazy/combination';
import '../../../src/core/i18n/lazy/confirmations';
import '../../../src/core/i18n/lazy/consumption';
import '../../../src/core/i18n/lazy/costs';
import '../../../src/core/i18n/lazy/credentials';
import '../../../src/core/i18n/lazy/deploy';
import '../../../src/core/i18n/lazy/device-card';
import '../../../src/core/i18n/lazy/devices';
import '../../../src/core/i18n/lazy/github';
import '../../../src/core/i18n/lazy/glance';
import '../../../src/core/i18n/lazy/handling';
import '../../../src/core/i18n/lazy/identities';
import '../../../src/core/i18n/lazy/login-check';
import '../../../src/core/i18n/lazy/mailbox';
import '../../../src/core/i18n/lazy/members';
import '../../../src/core/i18n/lazy/merge';
import '../../../src/core/i18n/lazy/milestone';
import '../../../src/core/i18n/lazy/model';
import '../../../src/core/i18n/lazy/modes';
import '../../../src/core/i18n/lazy/monitoring';
import '../../../src/core/i18n/lazy/monitors';
import '../../../src/core/i18n/lazy/offers';
import '../../../src/core/i18n/lazy/orgskills';
import '../../../src/core/i18n/lazy/platform-alerts';
import '../../../src/core/i18n/lazy/platform-fleet';
import '../../../src/core/i18n/lazy/profiles';
import '../../../src/core/i18n/lazy/pulls';
import '../../../src/core/i18n/lazy/query';
import '../../../src/core/i18n/lazy/records';
import '../../../src/core/i18n/lazy/repos';
import '../../../src/core/i18n/lazy/sublimits';
import '../../../src/core/i18n/lazy/subscription-login';
import '../../../src/core/i18n/lazy/subscriptions';
import '../../../src/core/i18n/lazy/subusage';
import '../../../src/core/i18n/lazy/support';
import '../../../src/core/i18n/lazy/ticketing';
import '../../../src/core/i18n/lazy/tickets';
import '../../../src/core/i18n/lazy/topicconfig';
import '../../../src/core/i18n/lazy/value';
import '../../../src/core/i18n/lazy/vault-view';
import '../../../src/core/i18n/lazy/watching';
import '../../../src/core/i18n/lazy/wg-settings';
import '../../../src/core/i18n/lazy/workconfig';
import '../../../src/core/i18n/lazy/workgroups';
import '../../../src/core/i18n/lazy/worknav';
import '../../../src/core/i18n/lazy/workvm';
import { cleanup, fireEvent, screen } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, describe, expect, it } from 'vitest';
import { Card } from '../../../src/ui/calm/Card';
import { Info, InfoField, InfoRow } from '../../../src/ui/calm/Info';
import { PageHead } from '../../../src/ui/calm/Page';
import { useI18n } from '../../../src/ui/i18n';
import { Sheet } from '../../../src/ui/responsive/Sheet';
import { readSource } from '../../helpers';
import { address, mount } from './harness';

afterEach(cleanup);

/** Each restored text: the source that shows it, the test id of its (i) there and its catalog key. */
const RESTORED: readonly (readonly [source: string, testId: string, key: string])[] = [
  ['src/ui/screens/wg-settings/AutoMergeSection.tsx', 'wg-settings.auto-merge.info', 'wg-settings.auto-merge.intro'],
  ['src/ui/screens/wg-settings/HubLeadsSection.tsx', 'wg-settings.hub-leads.info', 'wg-settings.hub-leads.intro'],
  ['src/ui/screens/wg-settings/MacBookingSection.tsx', 'wg-settings.mac.info', 'wg-settings.mac.intro'],
  ['src/ui/screens/wg-settings/MergeFields.tsx', 'wg-settings.merge.info', 'wg-settings.merge.hint'],
  ['src/ui/screens/wg-settings/WgSettingsScreen.tsx', 'wg-settings.protected.info', 'wg-settings.protected.hint'],
  ['src/ui/screens/wg-settings/WgSettingsScreen.tsx', 'wg-settings.repositories.info', 'wg-settings.repositories.hint'],
  ['src/ui/screens/wg-settings/ProductionLogsSection.tsx', 'wg-settings.logs.info', 'wg-settings.logs.intro'],
  ['src/ui/screens/wg-settings/ProfilesSection.tsx', 'wg-settings.profiles.info', 'profiles.hint'],
  ['src/ui/screens/wg-settings/SupportSection.tsx', 'support.section.info', 'support.section.title.info'],
  ['src/ui/screens/wg-settings/AgentDefaultSection.tsx', 'wg-settings.agent-default.info', 'combination.wg.intro'],
  ['src/ui/merges/MergeRequestSection.tsx', 'merge.approve.info', 'merge.approve.note'],
  ['src/ui/merges/MergeRequestSection.tsx', 'merge.info', 'merge.intro'],
  ['src/ui/merges/MergeRequestSection.tsx', 'merge.request.info', 'merge.progress.live'],
  ['src/ui/merges/MergeGrantsSection.tsx', 'merge.grants.info', 'merge.grants.intro'],
  ['src/ui/merges/MergeManagersSection.tsx', 'merge.managers.info', 'merge.managers.intro'],
  ['src/ui/screens/devices/DevicesScreen.tsx', 'devices.retired.info', 'devices.retired.body'],
  ['src/ui/task-tabs/details/TaskModel.tsx', 'task.model.info', 'model.task.next-turn'],
  ['src/ui/task-tabs/details/TaskHandling.tsx', 'task.handling.info', 'handling.task.next'],
  ['src/ui/screens/github-accounts/CompanyAccountsScreen.tsx', 'company-github.info', 'identities.company.intro'],
  [
    'src/ui/screens/github-accounts/CompanyAccountsScreen.tsx',
    'company-github.register.info',
    'identities.company.register.intro',
  ],
  ['src/ui/screens/members/AdmitSection.tsx', 'members.admit.info', 'members.admit.hint'],
  ['src/ui/screens/members/AdmitSection.tsx', 'members.admit.name.info', 'members.admit.name-hint'],
  ['src/ui/screens/members/AdmitSection.tsx', 'members.admit.default.info', 'members.invite.default'],
  ['src/ui/screens/members/InviteSection.tsx', 'members.invite.default.info', 'members.invite.default'],
  ['src/ui/screens/members/InviteSection.tsx', 'members.invite.message.info', 'members.invite.message.hint'],
  ['src/ui/subscriptions/UrgencyHolds.tsx', 'subscriptions.urgency.info', 'subscriptions.urgency.held'],
  ['src/ui/screens/subscriptions/SubscriptionsScreen.tsx', 'subscriptions.info', 'subscriptions.intro'],
  ['src/ui/screens/platform-alerts/PlatformAlertsScreen.tsx', 'platform-alerts.info', 'platform-alerts.info.what'],
  ['src/ui/screens/platform-alerts/PlatformAlertsScreen.tsx', 'platform-alerts.info', 'platform-alerts.info.no-data'],
  ['src/ui/screens/platform-alerts/PlatformAlertsScreen.tsx', 'platform-alerts.info', 'platform-alerts.info.stale'],
  ['src/ui/screens/platform-fleet/PlatformFleetScreen.tsx', 'platform-fleet.info', 'platform-fleet.intro'],
  ['src/ui/screens/platform-fleet/PlatformFleetScreen.tsx', 'platform-fleet.info', 'platform-fleet.live'],
  ['src/ui/screens/platform-fleet/PlatformFleetScreen.tsx', 'platform-fleet.info', 'platform-fleet.figure.vms.hint'],
  ['src/ui/screens/repos/ReposScreen.tsx', 'repos.info', 'repos.intro'],
  ['src/ui/screens/open-pulls/OpenPullsScreen.tsx', 'open-pulls.info', 'repos.open.intro'],
  ['src/ui/screens/open-pulls/OpenPullsScreen.tsx', 'open-pulls.person.info', 'repos.open.person.hint'],
  ['src/ui/screens/open-pulls/OnePullsPage.tsx', 'open-pulls.info', 'pulls.one.info'],
  ['src/ui/screens/open-pulls/OnePullsPage.tsx', 'open-pulls.info', 'pulls.one.info.person'],
  ['src/ui/screens/open-pulls/OnePullsPage.tsx', 'pulls.info', 'pulls.one.linked.info'],
  ['src/ui/screens/open-pulls/OnePullsPage.tsx', 'pulls.info', 'pulls.unknown.intro'],
  ['src/ui/screens/open-pulls/EveryOpenScreen.tsx', 'pulls.open.info', 'pulls.every.info'],
  ['src/ui/screens/open-pulls/EveryOpenScreen.tsx', 'pulls.open.info', 'pulls.every.release.intro'],
  ['src/ui/screens/pulls/PullsHubLists.tsx', 'pulls.all.info', 'pulls.every.linked.intro'],
  ['src/ui/screens/pulls/PullsHubLists.tsx', 'pulls.all.info', 'pulls.unknown.intro'],
  ['src/ui/screens/pulls/PullsHubLists.tsx', 'pulls.obligations.info', 'pulls.obligations.intro'],
  ['src/ui/screens/pulls/PullsObligationsScreen.tsx', 'pulls.obligations.info', 'pulls.obligations.intro'],
  ['src/ui/pulls/AutoMerge.tsx', 'pulls.auto-merge.info', 'pulls.auto-merge.intro'],
  ['src/ui/screens/pull-overview/PullOverviewScreen.tsx', 'pull-overview.info', 'repos.setting.intro'],
  ['src/ui/screens/merge-rules/MergeRulesScreen.tsx', 'merge-rules.info', 'repos.rules.intro'],
  ['src/ui/screens/merge-rules/ReleaseBranches.tsx', 'release-branches.info', 'repos.releases.intro'],
  ['src/ui/screens/costs/value/ValueScreen.tsx', 'value.info', 'value.intro'],
  ['src/ui/screens/costs/value/ValueSubscriptionsScreen.tsx', 'value.info', 'value.subscriptions.intro'],
  ['src/ui/subscriptions/UsageParts.tsx', 'subusage.figures.info', 'subusage.intro'],
  ['src/ui/screens/costs/CostsScreen.tsx', 'costs.info', 'costs.intro'],
  ['src/ui/screens/milestones/MilestonesScreen.tsx', 'milestones.info', 'milestone.intro'],
  ['src/ui/screens/topics/TopicsScreen.tsx', 'topics.info', 'worknav.topics.intro'],
  ['src/ui/screens/work-config/IssueTypesScreen.tsx', 'workconfig.types.info', 'workconfig.types.intro'],
  ['src/ui/screens/work-config/ResolutionsScreen.tsx', 'workconfig.resolutions.info', 'workconfig.resolutions.intro'],
  ['src/ui/screens/automation/RuleScreen.tsx', 'automation.runs.info', 'automation.runs.intro'],
  ['src/ui/screens/task/work/AutomationField.tsx', 'task.automation.offer.info', 'automation.task.offer.prompt.info'],
  ['src/ui/screens/task/TaskFields.tsx', 'task.start.info', 'tickets.start.prompt.info'],
  ['src/ui/screens/task/work/SprintField.tsx', 'task.sprint.points.info', 'backlog.field.points.hint'],
  ['src/ui/screens/tasks/CaptureWork.tsx', 'tickets.capture.points.info', 'backlog.field.points.hint'],
  ['src/ui/screens/tasks/CaptureForm.tsx', 'tickets.capture.info', 'tickets.capture.heading.info'],
  ['src/ui/screens/tasks/FieldsDialog.tsx', 'fields.info', 'ticketing.fields.new.info'],
  ['src/ui/screens/backlog/BacklogScreen.tsx', 'backlog.kanban.info', 'backlog.kanban.info'],
  ['src/ui/screens/backlog/BacklogScreen.tsx', 'backlog.create.name.info', 'backlog.create.name.hint'],
  ['src/ui/screens/backlog/BacklogScreen.tsx', 'backlog.start.utc', 'backlog.start.first.info'],
  ['src/ui/screens/workgroups/WorkgroupsScreen.tsx', 'workgroups.org-rename.info', 'workgroups.org-rename.note'],
  ['src/ui/screens/workgroups/WorkgroupsScreen.tsx', 'workgroups.placement.info', 'workgroups.placement.note'],
  [
    'src/ui/screens/workgroups/WorkgroupsScreen.tsx',
    'workgroups.placement.vm_per_task.info',
    'workgroups.placement.vm_per_task_note',
  ],
  ['src/ui/screens/workgroups/VmSwitchDialog.tsx', 'workgroups.vm-switch.dialog.info', 'workgroups.vm-switch.how'],
  ['src/ui/screens/topic-settings/TopicSettingsScreen.tsx', 'topicconfig.key.info', 'topicconfig.key.info'],
  ['src/ui/screens/topic-settings/TopicSettingsScreen.tsx', 'topicconfig.key.prefix.info', 'topicconfig.key.rule'],
  ['src/ui/screens/topic-settings/BoardsSection.tsx', 'topicconfig.boards.info', 'topicconfig.boards.computed.info'],
  ['src/ui/screens/topic-settings/BoardsSection.tsx', 'topicconfig.board.start', 'topicconfig.boards.start'],
  ['src/ui/screens/topic-settings/BoardsSection.tsx', 'topicconfig.filters.intro', 'topicconfig.boards.filters-intro'],
  ['src/ui/screens/milestones/MilestoneForm.tsx', 'milestone.form.time.info', 'milestone.form.time.info'],
  ['src/ui/screens/task/work/TimeField.tsx', 'task.time.estimate.info', 'watching.duration.hint'],
  ['src/ui/screens/monitors/MonitorsScreen.tsx', 'monitors.info', 'monitors.intro'],
  ['src/ui/screens/pulls/PullsScreen.tsx', 'pulls.info', 'pulls.intro'],
  ['src/ui/screens/monitoring/UnassignedScreen.tsx', 'monitoring.unassigned.info', 'monitoring.unassigned.hint'],
  ['src/ui/screens/deploy/DeployApprovalScreen.tsx', 'deploy.count.info', 'deploy.count.note'],
  ['src/ui/merges/MergeRequestSection.tsx', 'merge.info', 'merge.github_note'],
  ['src/ui/records/PullRecords.tsx', 'records.decision.info', 'records.decision.info.text'],
  ['src/ui/records/TodoList.tsx', 'todos.done.info', 'records.todo.done.note'],
  ['src/ui/cistart/CiStartSection.tsx', 'ci.start.info', 'ci.start.intro'],
  ['src/ui/cistart/CiStartSection.tsx', 'ci.start.names.info', 'ci.start.names.explain'],
  ['src/ui/screens/tasks/QueryBar.tsx', 'query.info', 'query.help'],
  ['src/ui/analysis/AnalysisButton.tsx', 'analysis.info', 'analysis.intro'],
  ['src/ui/screens/session/WorkvmPanel.tsx', 'workvm.panel.info', 'workvm.panel.release'],
  ['src/ui/composer/ModeChoice.tsx', 'composer.modes.info', 'modes.field.hint'],
  [
    'src/ui/screens/task-handling/TaskHandlingScreen.tsx',
    'task-handling.defaultHandling.info',
    'handling.settings.where.defaultHandling',
  ],
  ['src/ui/settings/sections/confirmations/index.tsx', 'confirmations.info', 'confirmations.explain'],
  ['src/ui/settings/sections/model/index.tsx', 'model.subagents.info', 'model.model.subagents.hint'],
  ['src/ui/settings/sections/model/index.tsx', 'model.fallback.info', 'model.fallback.own.off'],
  ['src/ui/settings/sections/model/index.tsx', 'model.fallback.info', 'model.fallback.platform.off'],
  ['src/ui/screens/task/UrgencyHoldLine.tsx', 'task.urgency-hold.info', 'model.urgency.hold.rule'],
  ['src/ui/screens/task/TaskAgentParts.tsx', 'task.details.agent.next.info', 'attention.next.nothing.info'],
  ['src/ui/screens/task/glance/GlancePullsScreen.tsx', 'glance.pulls.page.info', 'glance.pulls.all.note'],
  ['src/ui/screens/offers/Offers.tsx', 'offers.calc.info', 'offers.calc.lead'],
  ['src/ui/screens/subscriptions/SubscriptionsAllScreen.tsx', 'subscriptions.shared.info', 'subscriptions.shared.hint'],
  ['src/ui/subscriptions/AddSeveral.tsx', 'subbatch.info', 'subscription-login.batch.intro'],
  ['src/ui/screens/subscriptions/SubscriptionLimitsScreen.tsx', 'sublimits.info', 'sublimits.intro'],
  ['src/ui/subscriptions/UsageParts.tsx', 'subusage.figures.info', 'subusage.explain.total'],
  ['src/ui/subscriptions/UsageParts.tsx', 'subusage.figures.info', 'subusage.measured.none'],
  ['src/ui/subscriptions/UsageParts.tsx', 'subusage.figures.info', 'subusage.explain.tool'],
  ['src/ui/subscriptions/UsageOverview.tsx', 'subusage.dfx.info', 'subusage.dfx.intro'],
  ['src/ui/screens/costs/value/parts.tsx', 'value.info', 'value.note'],
  ['src/ui/screens/costs/value/parts.tsx', 'value.view.info', 'value.formula.subscription'],
  ['src/ui/screens/costs/value/parts.tsx', 'value.view.info', 'value.formula.api'],
  ['src/ui/screens/costs/value/ValueAssumptionsScreen.tsx', 'value.prices.info', 'value.prices.intro'],
  ['src/ui/task-tabs/consumption/ConsumptionTab.tsx', 'consumption.info', 'consumption.intro'],
  ['src/ui/task-tabs/consumption/ConsumptionTab.tsx', 'consumption.info', 'consumption.reserved.info'],
  ['src/ui/task-tabs/consumption/ConsumptionTab.tsx', 'consumption.info', 'consumption.equivalent.egress-info'],
  ['src/ui/screens/monitoring/CapacityCharts.tsx', 'monitoring.capacity.info', 'monitoring.capacity.intro'],
  ['src/ui/screens/monitoring/CapacityCharts.tsx', 'monitoring.capacity.info', 'monitoring.capacity.headroom'],
  ['src/ui/screens/monitoring/CapacityCharts.tsx', 'monitoring.runners.info', 'monitoring.runners.intro'],
  ['src/ui/screens/devices/DeviceCard.tsx', 'devices.item.values.info', 'device-card.host.source'],
  [
    'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
    'platform-fleet.devices.info',
    'platform-fleet.devices.source',
  ],
  [
    'src/ui/screens/platform-fleet/PlatformFleetScreen.tsx',
    'platform-fleet.device.values.info',
    'platform-fleet.host.note',
  ],
  [
    'src/ui/screens/platform-fleet/WorkStarts.tsx',
    'platform-fleet.work-starts.info',
    'platform-fleet.work-starts.source',
  ],
  ['src/ui/settings/sections/github/Release.tsx', 'github.release.info', 'github.release.label.info'],
  ['src/ui/settings/sections/credentials/HumanCheck.tsx', 'claude.verify.info', 'login-check.verify.about'],
  ['src/ui/settings/sections/credentials/OrgKas.tsx', 'orgkas.info', 'credentials.orgkas.intro'],
  ['src/ui/settings/sections/passkeys/AccountCode.tsx', 'passkeys.account-code.info', 'passkeys.account-code.about'],
  ['src/ui/settings/sections/vault/VaultPolicy.tsx', 'vault.policy.personal', 'vault-view.policy.personal'],
  ['src/ui/settings/sections/vault/VaultReveal.tsx', 'vault.reveal.info', 'vault-view.reveal.intro'],
  ['src/ui/settings/sections/vault/VaultVm.tsx', 'vault.vm.info', 'vault-view.vm.task.info'],
  ['src/ui/settings/sections/vault/VaultVm.tsx', 'vault.confirm.info', 'vault-view.confirm.session.info'],
  ['src/ui/settings/sections/github/ConnectFlow.tsx', 'github.token.info', 'github.token.intro'],
  ['src/ui/settings/sections/mailboxes/MailboxCard.tsx', 'mbcard.provider.info', 'mailbox.provider.again'],
  ['src/ui/settings/sections/org-skills/index.tsx', 'skills.info', 'orgskills.source.info'],
  ['src/ui/settings/sections/billing/index.tsx', 'billing.market.info', 'billing.market.about'],
  ['src/ui/shell/CreateOrgDialog.tsx', 'org-switcher.create.platform-note', 'orgs.create.platform-note'],
  ['src/ui/screens/wg-settings/GithubDefault.tsx', 'wg-settings.github.info', 'identities.wg-default.intro'],
  ['src/ui/screens/wg-settings/GithubDefault.tsx', 'wg-settings.github.info', 'identities.wg-default.none.about'],
  [
    'src/ui/screens/wg-settings/AutoMergeSection.tsx',
    'wg-settings.auto-merge.account.info',
    'wg-settings.auto-merge.account.hint',
  ],
  ['src/ui/screens/github-accounts/company.tsx', 'company-github.private.info', 'identities.company.private.about'],
  ['src/ui/screens/members/AccessParts.tsx', 'members.accounts.info', 'members.accounts.restricted.note'],
  ['src/ui/settings/sections/credentials/LoginFlow.tsx', 'login-stored.info', 'credentials.login.stored'],
];

/** The (i) several pages share through a component of their own: its name; every other one is written as `<Info …>`. */
const SHARED: Readonly<Record<string, string>> = {
  'src/ui/screens/costs/value/ValueScreen.tsx': 'ValueInfo',
  'src/ui/screens/costs/value/ValueSubscriptionsScreen.tsx': 'ValueInfo',
};

/** The file whose list pages hand their text to the one (i) of their shared frame (`LinkListPage`, `info`). */
const FRAMED = 'src/ui/screens/pulls/PullsHubLists.tsx';

/** The (i) with the text of `textKey` in the reader's locale, as a page shows it. */
function Probe({ textKey }: { readonly textKey: string }) {
  const { t } = useI18n();
  return (
    <Info topic="Topic" testId="probe">
      {t(textKey, { name: 'Main', seconds: '15' })}
    </Info>
  );
}

describe('Info', () => {
  it('is a named (i) that opens its explanation in a sheet, one paragraph per text, and closes it', () => {
    mount(
      <Info topic="Auto-merge" testId="probe">
        {'First rule.'}
        {'Second rule.'}
      </Info>,
    );
    const button = screen.getByTestId('probe');
    expect(button).toHaveAccessibleName('About “Auto-merge”');
    expect(button).toHaveAttribute('aria-haspopup', 'dialog');
    expect(screen.queryByTestId('probe.sheet')).toBeNull();
    fireEvent.click(button);
    expect(screen.getByRole('dialog', { name: 'Auto-merge' })).toBeInTheDocument();
    const paragraphs = screen.getByTestId('probe.text').querySelectorAll('p');
    expect([...paragraphs].map((item) => item.textContent)).toEqual(['First rule.', 'Second rule.']);
    expect(screen.getByTestId('probe.close')).toHaveTextContent('Close');
    fireEvent.click(screen.getByTestId('probe.close'));
    expect(screen.queryByTestId('probe.sheet')).toBeNull();
  });

  it('keeps its open state in the address under `urlKey`', () => {
    mount(
      <Info topic="Topic" testId="probe" urlKey="explain">
        {'Rule.'}
      </Info>,
    );
    expect(screen.queryByTestId('probe.sheet')).toBeNull();
    fireEvent.click(screen.getByTestId('probe'));
    expect(screen.getByTestId('probe.text')).toHaveTextContent('Rule.');
    expect(address()).toBe('/page?explain=1');
    fireEvent.keyDown(screen.getByTestId('probe.sheet'), { key: 'Escape' });
    expect(screen.queryByTestId('probe.sheet')).toBeNull();
    expect(address()).toBe('/page');
  });

  it('is named in German', () => {
    mount(
      <Info topic="Auto-Merge" testId="probe">
        {'Regel.'}
      </Info>,
      'de',
    );
    expect(screen.getByTestId('probe')).toHaveAccessibleName('Erklärung zu „Auto-Merge“');
    fireEvent.click(screen.getByTestId('probe'));
    expect(screen.getByTestId('probe.close')).toHaveTextContent('Schliessen');
  });

  it('inside a dialog closes only itself on Escape', () => {
    function Dialog() {
      const [open, setOpen] = useState(true);
      return open ? (
        <Sheet title="Outer" testId="outer" onClose={() => setOpen(false)}>
          <Info topic="Field" testId="probe">
            {'Rule.'}
          </Info>
        </Sheet>
      ) : null;
    }
    mount(<Dialog />);
    fireEvent.click(screen.getByTestId('probe'));
    fireEvent.keyDown(screen.getByTestId('probe.sheet'), { key: 'Escape' });
    expect(screen.queryByTestId('probe.sheet')).toBeNull();
    expect(screen.getByTestId('outer')).toBeInTheDocument();
  });

  it('stands beside a heading, a field and the head of a page or card, outside their names', () => {
    const info = (id: string) => (
      <Info topic="Topic" testId={id}>
        {'Rule.'}
      </Info>
    );
    mount(
      <>
        <PageHead title="Page" info={info('page.info')} testId="page" />
        <Card title="Card" info={info('card.info')} testId="card">
          <InfoRow info={info('row.info')}>
            <h3>Row</h3>
          </InfoRow>
          <InfoField info={info('field.info')}>
            <label>
              Field
              <input />
            </label>
          </InfoField>
        </Card>
      </>,
    );
    expect(screen.getByRole('heading', { level: 1 })).toHaveAccessibleName('Page');
    expect(screen.getByRole('heading', { level: 2 })).toHaveAccessibleName('Card');
    expect(screen.getByRole('heading', { level: 3 })).toHaveAccessibleName('Row');
    expect(screen.getByRole('textbox')).toHaveAccessibleName('Field');
    for (const id of ['page.info', 'card.info', 'row.info', 'field.info'])
      expect(screen.getByTestId(id)).toHaveAccessibleName('About “Topic”');
  });

  it('leaves a page head without an (i) as it was', () => {
    mount(<PageHead title="Page" testId="page" />);
    expect(screen.getByTestId('page.title').className).toContain('mr-auto');
  });
});

describe('the restored explanations', () => {
  // `infoId`, not `testId`: `vitest list` takes a call on a name that begins with "test" for a test of its own
  it.each(RESTORED)('%s shows %s behind the (i) %s', (source, infoId, key) => {
    const text = readSource(source);
    if (source === FRAMED) {
      const page = infoId.split('.')[1]!;
      const frames = text.split('<LinkListPage\n').slice(1);
      const frame = frames.find((part) => part.includes(`info={t('${key}')}`));
      expect(frame, `${key} in ${source}`).toContain(`page="${page}"`);
      expect(text).toMatch(/<Info topic=\{title\} testId=\{`pulls\.\$\{page\}\.info`\}>\s*\{info\}\s*<\/Info>/);
      return;
    }
    // the text is a child of the (i) of its place, not a sentence of the page
    const tag = SHARED[source] ?? 'Info';
    const at = text.indexOf(tag === 'Info' ? `testId="${infoId}"` : `<${tag} `);
    expect(at, `${infoId} in ${source}`).toBeGreaterThan(-1);
    const close = text.indexOf(`</${tag}>`, at);
    expect(text.slice(at, close)).toContain(`t('${key}'`);
  });

  it.each(['en', 'de'] as const)('opens each text in %s', (locale) => {
    for (const [, , key] of RESTORED) {
      mount(<Probe textKey={key} />, locale);
      fireEvent.click(screen.getByTestId('probe'));
      const shown = screen.getByTestId('probe.text').textContent;
      // the catalog's text, never its key
      expect(shown, key).not.toContain(key);
      expect(shown.length, key).toBeGreaterThan(20);
      cleanup();
    }
  });
});
