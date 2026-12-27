// The choice of one of the organizations the user manages (`useAdminOrgs`): one radio per organization in the shared
// searchable `Picker`, bounded however many there are. For the organization whose subscriptions "Manage subscriptions"
// shows, and for the target of a move.
import { useId, useMemo } from 'react';
import { privateOrgIds } from '../../core/credentials/orgkas';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { Picker } from '../lists/Picker';
import type { RowProps } from '../lists/WindowedList';
import { useAppEnv } from '../shell/context';
import { useOrgLabel, useOrgNames } from './orgNames';
import '../../core/i18n/lazy/subscription-login';

interface Choice {
  readonly org: string;
  readonly own: boolean;
  readonly text: string;
  readonly chosen: boolean;
  /** The radio group's name, one per shown choice. */
  readonly name: string;
  readonly testId: string;
  readonly choose: () => void;
}

const choiceKey = (item: Choice): string => item.org;
const choiceText = (item: Choice): string => item.text;
const choiceChosen = (item: Choice): string | null => (item.chosen ? item.text : null);

function ChoiceRow({ item }: RowProps<Choice>) {
  const label = useOrgLabel(item.org, item.own);
  return (
    <label className="flex min-h-11 items-center gap-2">
      <input type="radio" name={item.name} checked={item.chosen} onChange={item.choose} data-testid={item.testId} />
      {label}
    </label>
  );
}

export function OrgPicker({
  orgs,
  value,
  onChange,
  legend,
  testId,
}: {
  readonly orgs: readonly string[];
  readonly value: string | null;
  readonly onChange: (org: string) => void;
  readonly legend: string;
  readonly testId: string;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const own = useStore((state) => privateOrgIds(state).join(','), app.store);
  const names = useOrgNames(orgs);
  const group = useId();
  const items = useMemo(() => {
    const ownSet = new Set(own.split(','));
    return names.map(([org, name]): Choice => ({
      org,
      own: ownSet.has(org),
      // as the row names it (`useOrgLabel`), so the search and the line of the chosen one say the same
      text: ownSet.has(org) ? `${name || t('orgs.unnamed')} (${t('orgs.private')})` : name || t('orgs.unnamed'),
      chosen: org === value,
      name: group,
      testId: `${testId}.${org}`,
      choose: () => onChange(org),
    }));
  }, [names, own, value, onChange, group, testId, t]);
  return (
    <fieldset className="flex flex-col gap-1" data-testid={testId} data-chosen={value ?? ''}>
      <legend>{legend}</legend>
      <Picker
        items={items}
        getKey={choiceKey}
        text={choiceText}
        Row={ChoiceRow}
        testId={`${testId}.list`}
        label={t('subscription-login.org.search')}
        chosen={choiceChosen}
      />
    </fieldset>
  );
}
