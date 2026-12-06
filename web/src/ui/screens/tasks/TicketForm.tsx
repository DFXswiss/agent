// The fields of a captured task as a form (E-41, ADR-107 section 7), shared by "Capture task" and the task page's
// "Edit": title (required), description, person (members and agent accounts), topic (choose one, or create one inline:
// a `topic.profile` of the org), GitHub organisation and repository (suggestions, free input allowed; a repository
// `owner/name` fills the organisation when it is empty or still holds the owner this field last filled) and urgency
// (preset normal).
import { useId, useRef, useState } from 'react';
import { sendErrorCode } from '../../../core/tasks/send';
import { createTopic, type Topic, type Urgency, URGENCIES } from '../../../core/tasks/tickets';
import { useI18n } from '../../i18n';
import { useAppEnv } from '../../shell/context';
import { useGithubSuggestions, usePeople, useTopics } from './tickets';

/** What the form edits. */
export interface TicketValues {
  readonly title: string;
  readonly description: string;
  /** A user or agent ID, "" for nobody. */
  readonly assignee: string;
  /** A topic ID, "" for none. */
  readonly topic: string;
  readonly githubOrg: string;
  readonly githubRepo: string;
  readonly urgency: Urgency;
}

export const EMPTY_VALUES: TicketValues = {
  title: '',
  description: '',
  assignee: '',
  topic: '',
  githubOrg: '',
  githubRepo: '',
  urgency: 'normal',
};

export const INPUT = 'min-h-11 w-full rounded border border-gray-300 px-2';
const NEW_TOPIC = '#new';
/** A whole `owner/name`, the same boundary as the capture card (`tasks.js`). */
const REPO_OWNER = /^([^/\s]+)\/([^/\s]+)$/;

/** The fields (module comment); `prefix` makes the test IDs (`<prefix>.title`, …). */
export function TicketForm({
  org,
  wgs,
  values,
  onChange,
  disabled,
  prefix,
  layout = 'grid',
  focusTitle = false,
}: {
  readonly org: string;
  /** The workgroups whose repository lists are suggested. */
  readonly wgs: readonly string[];
  readonly values: TicketValues;
  readonly onChange: (values: TicketValues) => void;
  readonly disabled: boolean;
  readonly prefix: string;
  /** `contents` joins the parent's capture grid (the workgroup is the first cell). `grid` is the edit form. */
  readonly layout?: 'grid' | 'contents';
  /** Focus the title when the capture card opens. The edit form does not. */
  readonly focusTitle?: boolean;
}) {
  const { app } = useAppEnv();
  const { t, error } = useI18n();
  const id = useId();
  const people = usePeople(org);
  const known = useTopics(org);
  const suggestions = useGithubSuggestions(org, wgs);
  const filledOrg = useRef('');
  const [creating, setCreating] = useState(false);
  const [topicName, setTopicName] = useState('');
  const [made, setMade] = useState<Topic | null>(null);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  // a topic created here is a choice before its sealed event is read back
  const topics = made === null || known.some((topic) => topic.id === made.id) ? known : [...known, made];
  const set = (patch: Partial<TicketValues>) => onChange({ ...values, ...patch });
  const create = async () => {
    const name = topicName.trim();
    if (name === '') return;
    setBusy(true);
    setCode(null);
    try {
      const topic = await createTopic(app.tasks, org, name);
      setMade({ id: topic, name });
      set({ topic });
      setCreating(false);
      setTopicName('');
    } catch (failure) {
      setCode(sendErrorCode(failure));
    } finally {
      setBusy(false);
    }
  };
  const repoChanged = (repo: string) => {
    const owner = REPO_OWNER.exec(repo)?.[1] ?? '';
    const current = values.githubOrg.trim();
    const fill = owner !== '' && (current === '' || current === filledOrg.current);
    if (fill) filledOrg.current = owner;
    set({ githubRepo: repo, ...(fill ? { githubOrg: owner } : {}) });
  };
  const off = disabled || busy;
  return (
    <div className={layout === 'contents' ? 'dw-capture-fields' : 'dw-capture-grid'}>
      <label className="dw-filter-field dw-span-2" htmlFor={`${id}-title`}>
        <span>{t('tickets.field.title')}</span>
        <input
          id={`${id}-title`}
          value={values.title}
          maxLength={120}
          required
          disabled={off}
          autoFocus={focusTitle}
          onChange={(event) => set({ title: event.target.value })}
          data-testid={`${prefix}.title`}
        />
      </label>
      <label className="dw-filter-field dw-span-2" htmlFor={`${id}-description`}>
        <span>{t('tickets.field.description')}</span>
        <textarea
          id={`${id}-description`}
          value={values.description}
          maxLength={4096}
          disabled={off}
          onChange={(event) => set({ description: event.target.value })}
          data-testid={`${prefix}.description`}
        />
      </label>
      <label className="dw-filter-field" htmlFor={`${id}-person`}>
        <span>{t('tickets.field.person')}</span>
        <select
          id={`${id}-person`}
          value={values.assignee}
          disabled={off}
          onChange={(event) => set({ assignee: event.target.value })}
          data-testid={`${prefix}.person`}
        >
          <option value="">{t('tickets.person.none')}</option>
          {people.map((person) => (
            <option key={person.id} value={person.id}>
              {person.name}
            </option>
          ))}
        </select>
      </label>
      <div className="dw-topic-field">
        <label className="dw-filter-field" htmlFor={`${id}-topic`}>
          <span>{t('tickets.field.topic')}</span>
          <select
            id={`${id}-topic`}
            value={creating ? NEW_TOPIC : values.topic}
            disabled={off}
            onChange={(event) => {
              const value = event.target.value;
              setCreating(value === NEW_TOPIC);
              if (value !== NEW_TOPIC) set({ topic: value });
            }}
            data-testid={`${prefix}.topic`}
          >
            <option value="">{t('tickets.topic.none')}</option>
            {topics.map((topic) => (
              <option key={topic.id} value={topic.id}>
                {topic.name}
              </option>
            ))}
            <option value={NEW_TOPIC}>{t('tickets.topic.new')}</option>
          </select>
        </label>
        {creating && (
          <div className="dw-new-topic">
            <label className="dw-filter-field" htmlFor={`${id}-topic-name`}>
              <span>{t('tickets.topic.name')}</span>
              <input
                id={`${id}-topic-name`}
                value={topicName}
                maxLength={100}
                disabled={off}
                autoFocus
                onChange={(event) => setTopicName(event.target.value)}
                onKeyDown={(event) => {
                  if (event.key !== 'Enter') return;
                  event.preventDefault();
                  if (!off) void create();
                }}
                data-testid={`${prefix}.topic.name`}
              />
            </label>
            <button
              type="button"
              className="dw-btn dw-btn-ghost dw-topic-create"
              disabled={off || topicName.trim() === ''}
              onClick={() => void create()}
              data-testid={`${prefix}.topic.create`}
            >
              {t('tickets.topic.create')}
            </button>
          </div>
        )}
        {code !== null && (
          <p className="text-sm text-red-800" role="alert" data-testid={`${prefix}.topic.error`} data-code={code}>
            {t('tickets.topic.failed', { reason: error(code).title })}
          </p>
        )}
      </div>
      <label className="dw-filter-field" htmlFor={`${id}-org`}>
        <span>{t('tickets.field.github-org')}</span>
        <input
          id={`${id}-org`}
          value={values.githubOrg}
          list={`${id}-orgs`}
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          disabled={off}
          onChange={(event) => set({ githubOrg: event.target.value })}
          data-testid={`${prefix}.github-org`}
        />
        <datalist id={`${id}-orgs`}>
          {suggestions.orgs.map((entry) => (
            <option key={entry} value={entry} />
          ))}
        </datalist>
      </label>
      <label className="dw-filter-field" htmlFor={`${id}-repo`}>
        <span>{t('tickets.field.github-repo')}</span>
        <input
          id={`${id}-repo`}
          value={values.githubRepo}
          list={`${id}-repos`}
          placeholder={t('tickets.field.repo.placeholder')}
          autoCapitalize="off"
          autoCorrect="off"
          spellCheck={false}
          disabled={off}
          onChange={(event) => repoChanged(event.target.value)}
          data-testid={`${prefix}.github-repo`}
        />
        <datalist id={`${id}-repos`}>
          {suggestions.repos.map((entry) => (
            <option key={entry} value={entry} />
          ))}
        </datalist>
      </label>
      <label className="dw-filter-field" htmlFor={`${id}-urgency`}>
        <span>{t('tickets.field.urgency')}</span>
        <select
          id={`${id}-urgency`}
          value={values.urgency}
          disabled={off}
          onChange={(event) => set({ urgency: event.target.value as Urgency })}
          data-testid={`${prefix}.urgency`}
        >
          {URGENCIES.map((urgency) => (
            <option key={urgency} value={urgency}>
              {t(`tickets.urgency.${urgency}`)}
            </option>
          ))}
        </select>
      </label>
    </div>
  );
}
