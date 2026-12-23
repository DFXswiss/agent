// What a rule says in words (ADR-906 section 8; work package WM-15a): its scope, its trigger, its condition and its
// actions, each a whole sentence of the catalog in English and German, with the names the reader knows put in - a
// topic's, a person's, a status's or a resolution's sealed name. A name this reader cannot open or that is missing is
// the page's word for it, never an ID (rule E-19). One hook gathers the names (`useRuleWords`), so every place that
// shows a rule says it the same way.
import { useEffect, useMemo } from 'react';
import {
  type Action,
  type Condition,
  type Outcome,
  type Rule,
  type RuleProfile,
  type RuleState,
  type Trigger,
} from '../../../core/work/automation';
import { formatDay, isDay } from '../../../core/work/days';
import { selectMoveNames, selectWorkNames } from '../../../core/work/names';
import { conditionText } from '../../../core/work/rule-text';
import type { Directory } from '../../../core/tasks/directory';
import { useStore } from '../../hooks/useStore';
import { useI18n } from '../../i18n';
import { personName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { loadTopics, selectTopics } from '../../../core/tasks/tickets';
import { useDirectory } from '../tasks/hooks';
import '../../../core/i18n/lazy/automation';

type T = (key: string, params?: Record<string, string | number>) => string;

/** The task fields a trigger `field_changed` names and an action `field` sets, by the hub's codes (`trigger_fields()`
 *  and `SET_FIELDS` of `agent_hub.automation.catalog`; `tests/platform/hub/automation/test_page_words.py` holds them
 *  equal), each with a word of its own; a code the hub adds later is shown by its code until it has one. */
const FIELD_WORDS = new Set([
  'status',
  'urgency',
  'assignee_id',
  'topic_id',
  'status_id',
  'resolution_id',
  'issue_type',
  'type_id',
  'parent_id',
  'sprint_id',
  'points',
  'start_date',
  'due_date',
  'estimate_seconds',
  'remaining_seconds',
  'color',
]);

/** The words of a field (a trigger's or an action's). */
export function fieldWord(t: T, field: string): string {
  return FIELD_WORDS.has(field) ? t(`automation.field.${field}`) : field;
}

/** The text of a rule's name: the sealed name, or the page's words for a rule without one or one not readable here. */
export function ruleLabel(t: T, profile: RuleProfile | undefined): string {
  if (profile?.kind === 'named') return profile.name;
  return t(profile?.kind === 'locked' ? 'automation.rule.locked' : 'automation.rule.unnamed');
}

/** The words of a rule's state. */
export const stateWord = (t: T, state: RuleState): string => t(`automation.state.${state}`);

/** The words of a run's outcome. */
export const outcomeWord = (t: T, outcome: Outcome): string => t(`automation.outcome.${outcome}`);

/** A duration in whole seconds as its hours, minutes and seconds that are not zero ("2 h 30 min", "1 min 30 s"), each
 *  number as the reader's language writes it; no time at all is "0 min". */
function durationWords(t: T, locale: string, seconds: number): string {
  const whole = Math.round(Math.abs(seconds));
  const number = new Intl.NumberFormat(locale);
  const parts = (
    [
      ['hours', Math.floor(whole / 3600)],
      ['minutes', Math.floor((whole % 3600) / 60)],
      ['seconds', whole % 60],
    ] as const
  )
    .filter(([, count]) => count > 0)
    .map(([unit, count]) => t(`automation.duration.${unit}`, { count: number.format(count) }));
  if (parts.length === 0) return t('automation.duration.none');
  return `${seconds < 0 ? '-' : ''}${parts.join(' ')}`;
}

/** The names a rule's words put in, and the sentences built with them. */
export interface RuleWords {
  /** "The whole organization" or "The topic {topic}". */
  readonly scope: (rule: Pick<Rule, 'topic'>) => string;
  readonly trigger: (trigger: Trigger) => string;
  /** The sentences of the condition: who caused the change, and the query the task must match. */
  readonly condition: (condition: Condition) => readonly string[];
  readonly action: (action: Action) => string;
  readonly person: (id: string) => string;
  readonly directory: Directory;
}

/** The names of `org` and the sentences of a rule (module comment); `readable`: the reader opens the organization's
 *  sealed events (invariant 16), else no name is pulled and the neutral words stand. */
export function useRuleWords(org: string, readable: boolean): RuleWords {
  const { t, locale } = useI18n();
  const { app } = useAppEnv();
  // the topics' names are pulled only for a reader of the organization's scope: another reader reads nothing
  useEffect(() => {
    if (readable) loadTopics(app.tasks, org).catch(() => 0);
  }, [app, org, readable]);
  const topics = useStore(
    useMemo(() => selectTopics(org), [org]),
    app.store,
  );
  const directory = useDirectory(org, readable);
  const names = useStore(
    useMemo(() => selectWorkNames(org), [org]),
    app.store,
  );
  const moves = useStore(
    useMemo(() => selectMoveNames(org), [org]),
    app.store,
  );
  return useMemo(() => {
    const topicName = (id: string) => topics.find((topic) => topic.id === id)?.name ?? null;
    const person = (id: string) => personName(t, directory, id);
    const statusName = (id: string) => names.statuses.get(id) ?? null;
    const resolutionName = (id: string) => moves.resolutions.get(id) ?? null;
    const unknown = t('automation.value.unknown');
    const valueName = (field: string, value: string): string | null => {
      if (field === 'topic') return topicName(value);
      if (field === 'assignee' || field === 'reporter') return directory.members.has(value) ? person(value) : null;
      if (field === 'workflow_status') return statusName(value);
      if (field === 'resolution') return resolutionName(value);
      if (field === 'own_type') return names.types.get(value) ?? null;
      return null;
    };
    const fieldValue = (field: string, value: string | number): string => {
      if (typeof value === 'number') {
        return field === 'estimate_seconds' || field === 'remaining_seconds'
          ? durationWords(t, locale, value)
          : new Intl.NumberFormat(locale).format(value);
      }
      // a day as the reader's language writes it, the UTC day it is (invariant 15)
      if ((field === 'start_date' || field === 'due_date') && isDay(value)) return formatDay(value, locale);
      if (field === 'urgency') return t(`automation.urgency.${value}`);
      if (field === 'topic_id') return topicName(value) ?? t('automation.value.topic');
      if (field === 'resolution_id') return resolutionName(value) ?? t('automation.value.resolution');
      if (field === 'sprint_id') return t('automation.value.sprint');
      return value;
    };
    return {
      scope: (rule) => {
        if (rule.topic === null) return t('automation.scope.org');
        const name = topicName(rule.topic);
        return name === null ? t('automation.scope.topic-unknown') : t('automation.scope.topic', { topic: name });
      },
      trigger: (trigger) =>
        trigger.kind === 'field_changed'
          ? t('automation.trigger.field_changed', { field: fieldWord(t, trigger.field!) })
          : t(`automation.trigger.${trigger.kind}`),
      condition: (condition) => {
        const lines: string[] = [];
        if (condition.actor === 'person' || condition.actor === 'nobody') {
          lines.push(t(`automation.actor.${condition.actor}`));
        } else if (condition.actor !== undefined) {
          lines.push(t('automation.actor.one', { person: person(condition.actor) }));
        }
        if (condition.where !== undefined) {
          lines.push(t('automation.where', { query: conditionText(condition.where, valueName, unknown) }));
        }
        return lines.length === 0 ? [t('automation.condition.none')] : lines;
      },
      action: (action) => {
        switch (action.kind) {
          case 'status':
            if ('status' in action) {
              return t('automation.action.status', { status: t(`automation.category.${action.status}`) });
            }
            return statusName(action.status_id) === null
              ? t('automation.action.status-unknown')
              : t('automation.action.status', { status: statusName(action.status_id)! });
          case 'assign':
            if (action.to === 'nobody') return t('automation.action.unassign');
            // the person of the trigger has a sentence of its own: a name slot would break the sentence's grammar
            if (action.to === 'actor') return t('automation.action.assign-actor');
            return t('automation.action.assign', { person: person(action.to) });
          case 'field':
            return action.value === null
              ? t('automation.action.clear', { field: fieldWord(t, action.field) })
              : t('automation.action.field', {
                  field: fieldWord(t, action.field),
                  value: fieldValue(action.field, action.value),
                });
          case 'watch':
            return action.who === 'actor'
              ? t('automation.action.watch-actor')
              : t('automation.action.watch', { person: person(action.who) });
          case 'notify':
            return ['assignee', 'reporter', 'watchers', 'actor'].includes(action.to)
              ? t(`automation.action.notify.${action.to}`)
              : t('automation.action.notify-person', { person: person(action.to) });
          case 'offer':
            return t('automation.action.offer');
        }
      },
      person,
      directory,
    };
  }, [t, locale, topics, directory, names, moves]);
}
