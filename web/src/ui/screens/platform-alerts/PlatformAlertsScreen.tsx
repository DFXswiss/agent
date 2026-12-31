// The alert rules of the platform with their states (`/platform/alerts`, 06-web.md section 7.6a, ADR-4754): one list
// page (calm pages, ADR-796 C4) in the hub's order, the most urgent first, with a search, a filter by state and further
// orders. A row is a rule, or one thing of it that is not in order: its name, what it is about, its state in words with
// the ring of its tone, how long ago it took it (the exact time on demand), and for a rule without data the reason in
// words. The hub evaluates all rules in one pass, so the time of the evaluation stands once, above the list. "In order"
// is green only while that evaluation counts: from the end the hub names on, every state is shown as not known, in
// grey, with the last one it had. Read by `useAlerts`, kept current by the live channel. Only for platform admins,
// whose right the hub's route asks for: for anyone else the neutral "not available" page, and nothing is asked for.
import { hasRuleName } from '../../../core/i18n/lazy/platform-alerts';
import { useCallback, useMemo } from 'react';
import { type Alert, ALERT_STATES, alertKey } from '../../../core/platform/alerts';
import type { FilterDef } from '../../calm/FilterBar';
import { FullListPage, type SortDef } from '../../calm/FullListPage';
import { Info } from '../../calm/Info';
import { NameWithId } from '../../calm/NameWithId';
import { asGiven, byText } from '../../calm/orders';
import { ReadState } from '../../calm/ReadState';
import { StateLabel } from '../../calm/StateLabel';
import { TimeSentence } from '../../calm/TimeSentence';
import type { Tone } from '../../calm/tone';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { NotAvailable } from '../errors/pages';
import { usePlatformAdmin } from '../platform-fleet/usePlatformAdmin';
import { useAlerts } from './data';

type T = ReturnType<typeof useI18n>['t'];

/** The labels with a name of their own in the texts. The others of a row stand without one. */
const NAMED = [
  'app',
  'closed_by',
  'event',
  'hook',
  'identity',
  'kind',
  'lane',
  'outcome',
  'owner',
  'reason',
  'repository',
  'resource',
  'route',
] as const;
/** Labels that say nothing to a reader: the ID of the device (its name stands there), that of a VM (behind its copy
 *  control, 06-web.md section 12.3c C9), that of a statement (its text stands there), and that a rule is about the
 *  platform as a whole. */
const SILENT: readonly string[] = ['device', 'vm', 'statement', 'scope'];

interface Item {
  readonly alert: Alert;
  /** The evaluation behind the state no longer counts. */
  readonly stale: boolean;
}

const ruleName = (t: T, { rule, title }: Alert): string =>
  hasRuleName(rule) ? t(`platform-alerts.rule.${rule}`) : title;

/** What a row is about, '' for the rule as a whole. */
function subject(t: T, { labels, deviceName }: Alert): string {
  const device = labels.device === undefined ? [] : [deviceName ?? t('platform-alerts.device.unnamed')];
  const others = Object.entries(labels)
    .filter(([name]) => !SILENT.includes(name))
    .map(([name, value]) => {
      const known = NAMED.find((label) => label === name);
      return known === undefined
        ? value
        : t('platform-alerts.about', { name: t(`platform-alerts.label.${known}`), value });
    });
  return [...device, ...others].join(' · ');
}

const lastWord = (t: T, { state, critical }: Alert): string =>
  state === 'firing'
    ? t(critical ? 'platform-alerts.state.critical' : 'platform-alerts.state.warning')
    : t(`platform-alerts.state.${state}`);

const stateWord = (t: T, { alert, stale }: Item): string =>
  stale ? t('platform-alerts.state.unknown', { state: lastWord(t, alert) }) : lastWord(t, alert);

function toneOf({ alert: { state, critical }, stale }: Item): Tone {
  if (stale || state === 'no_data') return 'neutral';
  if (state === 'ok') return 'good';
  return state === 'firing' && critical ? 'bad' : 'warn';
}

function AlertRow({ item }: RowProps<Item>) {
  const { t } = useI18n();
  const { alert, stale } = item;
  const about = subject(t, alert);
  return (
    <div
      className="flex min-w-0 flex-wrap items-center justify-between gap-x-4 gap-y-1 text-sm"
      data-testid="platform-alerts.row"
      data-rule={alert.rule}
    >
      <div className="flex min-w-0 flex-1 basis-60 flex-col">
        <span className="min-w-0 font-medium text-gray-900 [overflow-wrap:anywhere]" data-testid="platform-alerts.name">
          {ruleName(t, alert)}
        </span>
        {about !== '' && (
          <span className="min-w-0 text-gray-600 [overflow-wrap:anywhere]" data-testid="platform-alerts.about">
            {about}
          </span>
        )}
        {alert.labels.vm !== undefined && (
          <span className="min-w-0 text-gray-600">
            <NameWithId name={t('platform-alerts.label.vm')} id={alert.labels.vm} testId="platform-alerts.vm" />
          </span>
        )}
        {alert.reason !== null && (
          <span className="min-w-0 text-gray-600" data-testid="platform-alerts.reason">
            {t(`platform-alerts.reason.${alert.reason}`)}
          </span>
        )}
      </div>
      <div className="flex min-w-0 flex-col gap-y-1 sm:items-end">
        <StateLabel
          label={stateWord(t, item)}
          tone={toneOf(item)}
          code={stale ? 'stale' : alert.state}
          testId="platform-alerts.state"
          wrap
        />
        <span className="text-gray-600" data-testid="platform-alerts.since">
          <TimeSentence
            text={(time) => t('platform-alerts.since', { time })}
            at={alert.since}
            testId="platform-alerts.since.time"
          />
        </span>
      </div>
    </div>
  );
}

const keyOf = (item: Item): string => alertKey(item.alert);
const matches = (item: Item, values: Readonly<Record<string, string>>): boolean =>
  values.state === '' || values.state === item.alert.state;

/** When the hub evaluated the rules, or since when it no longer does. */
function EvaluatedAt({ at, stale }: { readonly at: number; readonly stale: boolean }) {
  const { t } = useI18n();
  return (
    <p
      className="text-sm text-gray-600"
      role={stale ? 'status' : undefined}
      data-testid="platform-alerts.evaluated"
      data-stale={stale}
    >
      <TimeSentence
        text={(time) => t(stale ? 'platform-alerts.outdated' : 'platform-alerts.evaluated', { time })}
        at={at}
        variant={stale ? 'exact' : 'relative'}
        testId="platform-alerts.evaluated.time"
      />
    </p>
  );
}

export function PlatformAlertsScreen() {
  const { t, locale } = useI18n();
  const admin = usePlatformAdmin();
  const { alerts, evaluated, stale, error, reload } = useAlerts(admin === true);
  const items = useMemo(() => (alerts ?? []).map((alert): Item => ({ alert, stale })), [alerts, stale]);
  const text = useCallback(
    // the ID of a VM is not shown, but a copied one finds its row
    (item: Item) =>
      [ruleName(t, item.alert), subject(t, item.alert), stateWord(t, item), item.alert.labels.vm ?? ''].join(' '),
    [t],
  );
  const filters = useMemo<readonly FilterDef[]>(
    () => [
      {
        key: 'state',
        label: t('platform-alerts.filter.state'),
        options: ALERT_STATES.map((state) => ({ value: state, label: t(`platform-alerts.state.${state}`) })),
      },
    ],
    [t],
  );
  const sorts = useMemo<readonly SortDef<Item>[]>(
    () => [
      // the hub's order
      { id: 'urgent', label: t('platform-alerts.sort.urgent'), compare: asGiven },
      { id: 'since', label: t('platform-alerts.sort.since'), compare: (a, b) => b.alert.since - a.alert.since },
      { id: 'name', label: t('calm.list.sort.name'), compare: byText((item: Item) => ruleName(t, item.alert), locale) },
    ],
    [t, locale],
  );
  if (admin === false) return <NotAvailable testId="platform-alerts.forbidden" />;
  const title = t('platform-alerts.title');
  return (
    <FullListPage<Item>
      title={title}
      info={
        <Info topic={title} testId="platform-alerts.info">
          {t('platform-alerts.info.what')}
          {t('platform-alerts.info.no-data')}
          {t('platform-alerts.info.stale')}
        </Info>
      }
      testId="platform-alerts"
      {...(evaluated !== null && { intro: <EvaluatedAt at={evaluated.evaluatedAt} stale={stale} /> })}
      searchLabel={t('platform-alerts.search')}
      listId="platform.alerts"
      items={items}
      getKey={keyOf}
      Row={AlertRow}
      text={text}
      filters={filters}
      matches={matches}
      sorts={sorts}
      uncounted
      ready={alerts !== null}
      empty={
        alerts === null ? (
          <ReadState
            read={{ answer: alerts, error, reload }}
            failed="platform-alerts.failed"
            loading="platform-alerts.loading"
            testId="platform-alerts"
          />
        ) : (
          <p className="text-sm text-gray-600" data-testid="platform-alerts.empty">
            {t('platform-alerts.empty')}
          </p>
        )
      }
    />
  );
}
