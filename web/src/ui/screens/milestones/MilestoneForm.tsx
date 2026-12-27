// The form of a milestone (ADR-1049 section 9): `/o/:org/milestones/new` (`NewMilestoneScreen`) and
// `/o/:org/milestones/:milestone/edit` (`EditMilestoneScreen`). Title (one line, at most 120 characters) and goal (at
// most 500) are sealed under the key of the milestone's scope; the workgroup (none: the organization) is chosen once,
// at creation, among the scopes the person may create in (section 5); the target is a day, an optional time and the
// zone the person means, preset with the browser's; the responsible person is an active member (of a workgroup
// milestone one who writes there). The hub checks everything again and computes the due time; a refusal is shown in
// words with its code on request. An edit sends only what changed; a reached or cancelled milestone takes only a
// corrected title and goal.
import { type FormEvent, useId, useMemo, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import { localTimeZone } from '../../../core/i18n';
import { type Changes, createMilestone, editMilestone, milestoneErrorCode } from '../../../core/milestones/api';
import { ended, type Milestone } from '../../../core/milestones/model';
import { canManage, creatableScopes, responsibleCandidates } from '../../../core/milestones/rights';
import { GOAL_MAX, goalValid, type Profile, TITLE_MAX, titleValid } from '../../../core/milestones/sealed';
import { dayValid, targetOf, timeOfTarget, timeValid, zones } from '../../../core/milestones/target';
import type { Directory } from '../../../core/tasks/directory';
import { useI18n } from '../../i18n';
import { knownPersonName } from '../../names/names';
import { useAppEnv } from '../../shell/context';
import { LoadError } from '../errors/pages';
import { PRIMARY } from '../members/ActionDialog';
import { useDirectory, useOrgView } from '../tasks/hooks';
import { BackLink, Failure, Loading, milestonePath, useMilestoneDetail, useMilestoneName } from './parts';
import { Info, InfoField } from '../../calm/Info';
import { PAGE } from '../../calm/Page';

const MAIN = PAGE;
const FIELD = 'min-h-11 min-w-0 rounded border border-gray-300 bg-white px-2';
/** The value of the scope choice for the organization. */
const ORG_SCOPE = '';

export interface Values {
  readonly title: string;
  readonly goal: string;
  /** The workgroup, '' for the organization. */
  readonly scope: string;
  readonly day: string;
  readonly time: string;
  readonly zone: string;
  readonly responsible: string;
}

/** The fields of a form and the checks of their form (the hub checks them again). */
function useFields(initial: Values) {
  const [values, setValues] = useState(initial);
  const set = (name: keyof Values) => (value: string) => setValues((before) => ({ ...before, [name]: value }));
  const valid = {
    title: titleValid(values.title),
    goal: goalValid(values.goal),
    day: dayValid(values.day),
    time: timeValid(values.time),
    responsible: values.responsible !== '',
  };
  return { values, set, valid };
}

interface FormProps {
  readonly org: string;
  readonly directory: Directory;
  readonly initial: Values;
  /** The scopes to choose from; null: the scope is fixed (an edit). */
  readonly scopes: readonly string[] | null;
  /** The responsible persons per chosen scope. */
  readonly candidates: (scope: string) => readonly string[];
  /** Only title and goal may change (an ended milestone). */
  readonly textOnly: boolean;
  readonly submitLabel: string;
  readonly onSubmit: (values: Values) => Promise<unknown>;
  readonly testId: string;
}

function Form(props: FormProps) {
  const { org, directory, initial, scopes, candidates, textOnly, testId } = props;
  const { t } = useI18n();
  const ids = {
    title: useId(),
    goal: useId(),
    scope: useId(),
    day: useId(),
    time: useId(),
    zone: useId(),
    person: useId(),
  };
  const { values, set, valid } = useFields(initial);
  const [busy, setBusy] = useState(false);
  const [code, setCode] = useState<string | null>(null);
  const zoneList = useMemo(() => zones(values.zone), [values.zone]);
  const people = candidates(values.scope);
  const ready =
    valid.title &&
    valid.goal &&
    (textOnly || (valid.day && valid.time && valid.responsible && people.includes(values.responsible)));
  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setBusy(true);
    setCode(null);
    try {
      await props.onSubmit(values);
    } catch (failure) {
      setCode(milestoneErrorCode(failure));
      setBusy(false);
    }
  };
  const label = 'flex min-w-0 flex-col gap-1 text-sm';
  return (
    <form className="flex min-w-0 flex-col gap-4" onSubmit={(event) => void submit(event)} data-testid={testId}>
      <label htmlFor={ids.title} className={label}>
        {t('milestone.form.title', { max: TITLE_MAX })}
        <input
          id={ids.title}
          className={FIELD}
          value={values.title}
          aria-invalid={values.title !== '' && !valid.title}
          onChange={(event) => set('title')(event.target.value)}
          data-testid={`${testId}.title`}
        />
      </label>
      <label htmlFor={ids.goal} className={label}>
        {t('milestone.form.goal', { max: GOAL_MAX })}
        <textarea
          id={ids.goal}
          className={`${FIELD} min-h-24 py-2`}
          value={values.goal}
          aria-invalid={values.goal !== '' && !valid.goal}
          onChange={(event) => set('goal')(event.target.value)}
          data-testid={`${testId}.goal`}
        />
      </label>
      {scopes !== null && (
        <label htmlFor={ids.scope} className={label}>
          {t('milestone.form.scope')}
          <select
            id={ids.scope}
            className={FIELD}
            value={values.scope}
            onChange={(event) => set('scope')(event.target.value)}
            data-testid={`${testId}.scope`}
          >
            {scopes.map((scope) => (
              <option key={scope} value={scope}>
                {scope === ORG_SCOPE
                  ? t('milestone.form.scope.org')
                  : (directory.workgroups.get(scope) ?? t('milestone.wg.unnamed'))}
              </option>
            ))}
          </select>
        </label>
      )}
      <fieldset className="flex min-w-0 flex-wrap gap-4" disabled={textOnly}>
        <legend className="mb-1 text-sm">{t('milestone.form.target')}</legend>
        <label htmlFor={ids.day} className={label}>
          {t('milestone.form.day')}
          <input
            id={ids.day}
            type="date"
            className={FIELD}
            value={values.day}
            aria-invalid={values.day !== '' && !valid.day}
            onChange={(event) => set('day')(event.target.value)}
            data-testid={`${testId}.day`}
          />
        </label>
        <InfoField
          info={
            <Info topic={t('milestone.form.time')} testId="milestone.form.time.info">
              {t('milestone.form.time.info')}
            </Info>
          }
        >
          <label htmlFor={ids.time} className={label}>
            {t('milestone.form.time')}
            <input
              id={ids.time}
              type="time"
              className={FIELD}
              value={values.time}
              aria-invalid={!valid.time}
              onChange={(event) => set('time')(event.target.value)}
              data-testid={`${testId}.time`}
            />
          </label>
        </InfoField>
        <label htmlFor={ids.zone} className={label}>
          {t('milestone.form.zone')}
          <select
            id={ids.zone}
            className={FIELD}
            value={values.zone}
            onChange={(event) => set('zone')(event.target.value)}
            data-testid={`${testId}.zone`}
          >
            {zoneList.map((zone) => (
              <option key={zone} value={zone}>
                {zone}
              </option>
            ))}
          </select>
        </label>
      </fieldset>
      <label htmlFor={ids.person} className={label}>
        {t('milestone.form.responsible')}
        <select
          id={ids.person}
          className={FIELD}
          value={values.responsible}
          disabled={textOnly}
          onChange={(event) => set('responsible')(event.target.value)}
          data-testid={`${testId}.responsible`}
        >
          <option value="">{t('milestone.form.responsible.choose')}</option>
          {people.map((person) => (
            <option key={person} value={person}>
              {knownPersonName(t, directory, person) ?? t('milestone.person.unknown')}
            </option>
          ))}
        </select>
      </label>
      {code !== null && <Failure code={code} testId={`${testId}.error`} />}
      <span className="flex flex-wrap gap-4">
        <button type="submit" className={PRIMARY} disabled={busy || !ready} data-testid={`${testId}.submit`}>
          {props.submitLabel}
        </button>
        <BackLink to={milestonePath(org)} label={t('milestone.form.cancel')} testId={`${testId}.cancel`} />
      </span>
    </form>
  );
}

export function NewMilestoneScreen() {
  const { org } = useParams() as { readonly org: string };
  const { t } = useI18n();
  const { app } = useAppEnv();
  const navigate = useNavigate();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  if (state === null || userId === null) {
    return (
      <main className={MAIN} data-testid="milestone.new">
        <Loading testId="milestone.new.loading" />
      </main>
    );
  }
  const scopes = creatableScopes(state, userId).map((scope) => scope ?? ORG_SCOPE);
  return (
    <main className={MAIN} data-testid="milestone.new">
      <BackLink to={milestonePath(org)} label={t('milestone.title')} testId="milestone.new.back" />
      <h1 className="text-[26px] leading-8 font-bold tracking-tight">{t('milestone.new.title')}</h1>
      {scopes.length === 0 ? (
        <p className="text-gray-700" data-testid="milestone.new.none">
          {t('milestone.new.none')}
        </p>
      ) : (
        <Form
          org={org}
          directory={directory}
          initial={{
            title: '',
            goal: '',
            scope: scopes[0]!,
            day: '',
            time: '',
            zone: localTimeZone(),
            responsible: userId,
          }}
          scopes={scopes}
          candidates={(scope) => responsibleCandidates(state, scope === ORG_SCOPE ? null : scope)}
          textOnly={false}
          submitLabel={t('milestone.new.submit')}
          onSubmit={async (values) => {
            const id = await createMilestone(app.tasks, org, {
              wgId: values.scope === ORG_SCOPE ? null : values.scope,
              responsibleId: values.responsible,
              target: targetOf(values.day, values.time, values.zone),
              profile: { title: values.title, goal: values.goal },
            });
            void navigate(milestonePath(org, id));
          }}
          testId="milestone.new.form"
        />
      )}
    </main>
  );
}

/** What an edit sends: the parts that differ from the milestone as it was read. */
export function changesOf(milestone: Milestone, profile: Profile | null, values: Values, textOnly: boolean): Changes {
  const target = targetOf(values.day, values.time, values.zone);
  const before = milestone.target;
  const targetChanged =
    before.day !== target.day || timeOfTarget(before) !== values.time || before.zone !== target.zone;
  const profileChanged = profile === null || profile.title !== values.title || profile.goal !== values.goal;
  return {
    ...(!textOnly && targetChanged && { target }),
    ...(!textOnly && values.responsible !== milestone.responsible_id && { responsibleId: values.responsible }),
    ...(profileChanged && { profile: { title: values.title, goal: values.goal } }),
  };
}

export function EditMilestoneScreen() {
  const { org, milestone: id } = useParams() as { readonly org: string; readonly milestone: string };
  const { t } = useI18n();
  const { app } = useAppEnv();
  const navigate = useNavigate();
  const name = useMilestoneName();
  const { state, userId } = useOrgView(org);
  const directory = useDirectory(org, state !== null);
  // the form needs the milestone alone: the least of its parts the hub answers
  const read = useMilestoneDetail(org, id, 1);
  const detail = read.value;
  const back = (
    <BackLink to={milestonePath(org, id)} label={name(detail?.profile ?? null)} testId="milestone.edit.back" />
  );
  // a failed read is the shared error page (06-web.md section 12.6): not found and forbidden alike "not available"
  if (read.code !== null) return <LoadError code={read.code} testId="milestone.edit.error" retry={read.reload} />;
  if (detail === null || state === null || userId === null) {
    return (
      <main className={MAIN} data-testid="milestone.edit">
        {back}
        <Loading testId="milestone.edit.loading" />
      </main>
    );
  }
  const { milestone, profile } = detail;
  const textOnly = ended(milestone);
  const scope = milestone.wg_id ?? ORG_SCOPE;
  return (
    <main className={MAIN} data-testid="milestone.edit">
      {back}
      <h1 className="text-[26px] leading-8 font-bold tracking-tight">{t('milestone.edit.title')}</h1>
      {!canManage(state, userId, milestone) ? (
        <p className="text-gray-700" data-testid="milestone.edit.forbidden">
          {t('milestone.edit.forbidden')}
        </p>
      ) : (
        <>
          {textOnly && (
            <p className="text-sm text-gray-700" data-testid="milestone.edit.ended">
              {t('milestone.edit.ended')}
            </p>
          )}
          <Form
            // a new answer of the hub fills the form anew
            key={milestone.updated_at}
            org={org}
            directory={directory}
            initial={{
              title: profile?.title ?? '',
              goal: profile?.goal ?? '',
              scope,
              day: milestone.target.day,
              time: timeOfTarget(milestone.target),
              zone: milestone.target.zone,
              responsible: milestone.responsible_id,
            }}
            scopes={null}
            candidates={() => responsibleCandidates(state, milestone.wg_id)}
            textOnly={textOnly}
            submitLabel={t('milestone.edit.submit')}
            onSubmit={async (values) => {
              const changes = changesOf(milestone, profile, values, textOnly);
              if (Object.keys(changes).length > 0) await editMilestone(app.tasks, org, milestone, changes);
              void navigate(milestonePath(org, id));
            }}
            testId="milestone.edit.form"
          />
        </>
      )}
    </main>
  );
}
