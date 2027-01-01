// What an alert is called and what it is about, in the words of the page of the alert rules (06-web.md section 7.6a) and
// of the operations page, which names the firing ones (section 7.8).
import { hasRuleName } from '../../../core/i18n/lazy/platform-alerts';
import type { Alert } from '../../../core/platform/alerts';
import type { useI18n } from '../../i18n';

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
  'vm',
] as const;
/** Labels that say nothing to a reader: the ID of the device (its name stands there), that of a statement (its text
 *  stands there), and that a rule is about the platform as a whole. */
const SILENT: readonly string[] = ['device', 'statement', 'scope'];

export const ruleName = (t: T, { rule, title }: Pick<Alert, 'rule' | 'title'>): string =>
  hasRuleName(rule) ? t(`platform-alerts.rule.${rule}`) : title;

/** What a row is about, '' for the rule as a whole. `apart` are the labels the caller shows in a way of its own. */
export function subject(
  t: T,
  { labels, deviceName }: Pick<Alert, 'labels' | 'deviceName'>,
  apart: readonly string[] = [],
): string {
  const device = labels.device === undefined ? [] : [deviceName ?? t('platform-alerts.device.unnamed')];
  const others = Object.entries(labels)
    .filter(([name]) => !SILENT.includes(name) && !apart.includes(name))
    .map(([name, value]) => {
      const known = NAMED.find((label) => label === name);
      return known === undefined
        ? value
        : t('platform-alerts.about', { name: t(`platform-alerts.label.${known}`), value });
    });
  return [...device, ...others].join(' · ');
}
