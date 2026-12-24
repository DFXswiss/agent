// The parts of the automation pages (ADR-906 section 8; work package WM-15a): a rule's row, the dialog that saves one
// of the ready rules as a rule of the organization or of a topic, and the dialog of a rule's name and description. Both
// dialogs write the hub's row first and the sealed name after it (`core/work/automation.ts`); one closed after it wrote
// anything lets its page read again, so the page never shows less than the hub holds.
import { type ReactNode, type RefObject, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { uuid7 } from '../../../core/encoding/ids';
import { HubError } from '../../../core/net/signedFetch';
import {
  AccessLost,
  checkedDescription,
  checkedRuleName,
  createRule,
  recheckRule,
  type Rule,
  RULE_DESCRIPTION_MAX,
  RULE_NAME_MAX,
  type RuleProfile,
  type RuleSpec,
  type Template,
  writeRuleProfile,
} from '../../../core/work/automation';
import { focusHeadingAfter } from '../../a11y/focusHeading';
import { ReadState } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import type { RowProps } from '../../lists/WindowedList';
import { DIALOG_BUTTON, DialogActions, Sheet } from '../../responsive/Sheet';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { PRIMARY } from '../task/look';
import { INPUT, NAME_LOCKED, writeCode } from '../work-config/parts';
import type { VisitRead } from './hooks';
import { ruleLabel, type RuleWords, stateWord } from './words';
import '../../../core/i18n/lazy/automation';

/** The organization's automation page, its full list, and the page of one rule with the full list of its runs. */
export const automationPath = (org: string) => `/o/${encodeURIComponent(org)}/settings/automation`;
export const automationAllPath = (org: string) => `${automationPath(org)}/all`;
export const rulePath = (org: string, rule: string) => `${automationPath(org)}/rules/${encodeURIComponent(rule)}`;
export const runsPath = (org: string, rule: string, wg: string) =>
  `${rulePath(org, rule)}/runs?workgroup=${encodeURIComponent(wg)}`;

/** A rule as a row shows it. */
export interface RuleItem {
  readonly rule: Rule;
  readonly profile: RuleProfile | undefined;
  readonly label: string;
  readonly scope: string;
  readonly to: string;
}

/** The items of `rules` (`words` names their scope). */
export function ruleItems(
  org: string,
  rules: readonly Rule[],
  profiles: ReadonlyMap<string, RuleProfile>,
  words: RuleWords,
  t: (key: string) => string,
): RuleItem[] {
  return rules.map((rule) => {
    const profile = profiles.get(rule.id);
    return { rule, profile, label: ruleLabel(t, profile), scope: words.scope(rule), to: rulePath(org, rule.id) };
  });
}

export const ruleKey = (item: RuleItem): string => item.rule.id;

/**
 * A control that can go while it has the focus - "New rule" once the organization is full or the right is lost, the
 * rule's actions once it is archived or no longer editable, the choice of the workgroup once one is no longer read -
 * hands the focus on to the page's heading when it goes (`focusHeadingAfter`, as the calm read state's "Reload" does),
 * never to the body; a notice that takes the focus for its action (`NoticeLine`) is served first.
 */
export function useHandOnFocus<T extends HTMLElement>(): RefObject<T> {
  const ref = useRef<T>(null);
  useLayoutEffect(() => {
    const node = ref.current;
    return () => {
      if (node !== null && node.contains(document.activeElement)) focusHeadingAfter();
    };
  }, []);
  return ref;
}

/**
 * Whether a dialog may still send the next request of its save: `access` as it is now (set after each render), false
 * once the dialog is gone. Asked before each further request (`createRule`, `writeRuleProfile`): a request already on its
 * way cannot be recalled, but none follows it once the access is lost (invariant 16).
 */
function useStillAllowed(access: boolean): () => boolean {
  const now = useRef(access);
  useLayoutEffect(() => {
    now.current = access;
  });
  useLayoutEffect(
    () => () => {
      now.current = false;
    },
    [],
  );
  return useCallback(() => now.current, []);
}

/** Controls that can go while one of them has the focus, wrapped without a box of their own (`useHandOnFocus`). */
export function HandsOnFocus({ children }: { readonly children: ReactNode }) {
  const ref = useHandOnFocus<HTMLDivElement>();
  return (
    <div ref={ref} className="contents">
      {children}
    </div>
  );
}

/** A failed read of the names a page shows (`usePageNames`): its reason and "Reload" above the page, which keeps what it
 *  shows with the words for a name not known here (06-web.md section 12.1g); nothing while no read failed. */
export function NamesFailure({ read, reload }: { readonly read: VisitRead<unknown>; readonly reload: () => void }) {
  if (read.status !== 'error') return null;
  return (
    <ReadState
      read={{ answer: true, error: read.code, reload }}
      failed="automation.names.failed"
      // never shown: the failure is said only beside what the page shows
      loading="automation.rules.loading"
      testId="automation.names"
    />
  );
}

/** One rule: its name as the link to its page, what it applies to and its state. */
export function RuleRow({ item }: RowProps<RuleItem>) {
  const { t } = useI18n();
  return (
    <div className="flex min-w-0 flex-col gap-1 py-1" data-testid="automation.rule" data-rule={item.rule.id}>
      <Link
        to={item.to}
        className={`min-h-11 [overflow-wrap:anywhere] underline md:min-h-0 ${
          item.profile?.kind === 'named' ? 'text-blue-800' : 'italic text-blue-800'
        }`}
        data-testid="automation.rule.link"
      >
        {item.label}
      </Link>
      <span className="text-xs text-theme-text-muted" data-testid="automation.rule.facts">
        {t('automation.rule.facts', { scope: item.scope, state: stateWord(t, item.rule.state) })}
      </span>
    </div>
  );
}

/** The fields of a rule's name and description, shared by both dialogs. */
function ProfileFields({
  id,
  name,
  description,
  busy,
  invalid,
  onName,
  onDescription,
}: {
  readonly id: string;
  readonly name: string;
  readonly description: string;
  readonly busy: boolean;
  readonly invalid: 'name' | 'description' | null;
  readonly onName: (text: string) => void;
  readonly onDescription: (text: string) => void;
}) {
  const { t } = useI18n();
  return (
    <>
      <div className="flex min-w-0 flex-col gap-1">
        <label htmlFor={`${id}-name`} className="text-sm font-medium text-theme-text">
          {t('automation.dialog.name')}
        </label>
        <input
          id={`${id}-name`}
          className={INPUT}
          value={name}
          disabled={busy}
          aria-invalid={invalid === 'name' ? true : undefined}
          aria-describedby={invalid === 'name' ? `${id}-invalid` : undefined}
          onChange={(event) => onName(event.target.value)}
          data-testid="automation.dialog.name"
        />
      </div>
      <div className="flex min-w-0 flex-col gap-1">
        <label htmlFor={`${id}-description`} className="text-sm font-medium text-theme-text">
          {t('automation.dialog.description')}
        </label>
        <textarea
          id={`${id}-description`}
          className={`${INPUT} min-h-24 py-1`}
          value={description}
          disabled={busy}
          aria-invalid={invalid === 'description' ? true : undefined}
          aria-describedby={invalid === 'description' ? `${id}-invalid` : undefined}
          onChange={(event) => onDescription(event.target.value)}
          data-testid="automation.dialog.description"
        />
      </div>
      {invalid !== null && (
        <p id={`${id}-invalid`} className="text-xs text-theme-danger-text" data-testid="automation.dialog.invalid">
          {t(invalid === 'name' ? 'automation.dialog.name-invalid' : 'automation.dialog.description-invalid', {
            count: invalid === 'name' ? RULE_NAME_MAX : RULE_DESCRIPTION_MAX,
          })}
        </p>
      )}
    </>
  );
}

/** The checked name and description, or which of them breaks the contract. */
function checked(name: string, description: string) {
  const goodName = checkedRuleName(name);
  if (goodName === null) return { invalid: 'name' as const };
  const goodDescription = checkedDescription(description);
  if (goodDescription === null) return { invalid: 'description' as const };
  return { name: goodName, description: goodDescription };
}

/** The words of a ready rule: its own name and sentence where the page knows its code, else the rule's sentences. */
export function templateWords(t: (key: string) => string, words: RuleWords, template: Template) {
  const known = ['children_done_parent_done', 'pull_merged_task_done', 'in_progress_without_agent_offer'];
  if (known.includes(template.template)) {
    return {
      name: t(`automation.template.${template.template}.name`),
      what: t(`automation.template.${template.template}.what`),
    };
  }
  const what = [words.trigger(template.rule.trigger), ...template.rule.actions.map(words.action)].join(' ');
  return { name: t('automation.template.other'), what };
}

/** A new rule as submitted: the rule, its name and its description. */
interface Submission {
  readonly spec: RuleSpec;
  readonly name: string;
  readonly description: string;
}

/**
 * The dialog that saves a ready rule (module comment) for the whole organization (`topic` null) or for one topic: the
 * person picks a ready rule, names it, may describe it and chooses whether it runs at once. The rule's ID is chosen once,
 * so a save repeated after a lost answer is the same rule. After a creation without an answer the submission is held:
 * nothing of it can be changed, "Try again" recovers exactly it, and only when the stored rule is exactly it is it named
 * and announced; a stored rule another admin changed or archived since is told with a link to it, and nothing more is
 * written. A name tried again after it failed reads the stored rule again first, with the same outcome.
 */
export function NewRuleDialog({
  org,
  topic,
  templates,
  words,
  permitted,
  access,
  onClose,
  onSaved,
}: {
  readonly org: string;
  readonly topic: string | null;
  readonly templates: readonly Template[];
  readonly words: RuleWords;
  /** Whether a new rule is still permitted (the organization not full, the reader an admin of its scope): once not, a
   *  dialog not submitted yet closes; a submitted one stays, so its creation can be recovered. */
  readonly permitted: boolean;
  /** Whether the reader still has the organization's scope and is its admin: without it a submitted dialog stays as it
   *  is, nothing in it can be changed, and it sends no further request - no creation, no read of the stored rule, no
   *  name - until the access is back (invariant 16); a request already on its way cannot be recalled. */
  readonly access: boolean;
  /** Closed without a finished save; `wrote`: the rule was stored and its name failed, so the page reads again. */
  readonly onClose: (wrote: boolean) => void;
  readonly onSaved: (label: string) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [id] = useState(() => uuid7(app.tasks.now()));
  const [chosen, setChosen] = useState(0);
  // the page opens the dialog only with at least one ready rule
  const [name, setName] = useState(() => templateWords(t, words, templates[0]!).name);
  const [named, setNamed] = useState(false);
  const [description, setDescription] = useState('');
  const [enabled, setEnabled] = useState(true);
  // the rule as its creation stored it, once stored: a name tried again is written only while the rule still is it
  const [storedSpec, setStoredSpec] = useState<RuleSpec | null>(null);
  const stored = storedSpec !== null;
  const [busy, setBusy] = useState(false);
  const [invalid, setInvalid] = useState<'name' | 'description' | null>(null);
  const [failure, setFailure] = useState<{ readonly code: string; readonly stored: boolean } | null>(null);
  // a submission whose creation has no answer (it may be stored): held as submitted, tried again only as it is
  const [held, setHeld] = useState<Submission | null>(null);
  // the rule a held submission stored, which another admin changed or archived since: nothing more is written
  const [changed, setChanged] = useState<Rule | null>(null);
  const locked = held !== null || changed !== null;
  // closed after it may have stored the rule: the page reads again
  const wrote = stored || locked;
  // what the person may still change: nothing while a save runs, the submission is held or the access is gone; the ready
  // rule and its switch also nothing once the rule is stored
  const fixed = busy || locked || !access;
  // whether the person submitted the dialog once: only a dialog never submitted closes when a new rule is no longer
  // permitted, so a creation that may be stored is never given up unseen
  const [submitted, setSubmitted] = useState(false);
  useEffect(() => {
    if (!permitted && !submitted) onClose(false);
  }, [permitted, submitted, onClose]);
  const choose = (index: number) => {
    setChosen(index);
    // the name follows the choice until the person typed one of their own
    if (!named) setName(templateWords(t, words, templates[index]!).name);
  };
  const allowed = useStillAllowed(access);
  const save = async () => {
    if (!allowed()) return;
    let submitted = held;
    if (submitted === null) {
      const found = checked(name, description);
      if ('invalid' in found) {
        setInvalid(found.invalid);
        return;
      }
      // a stored rule keeps the rule its creation submitted; only its name and description are typed anew
      submitted = { spec: storedSpec ?? { ...templates[chosen]!.rule, topic_id: topic, enabled }, ...found };
    }
    setInvalid(null);
    setSubmitted(true);
    setBusy(true);
    setFailure(null);
    let rowStored = stored;
    try {
      // a save repeated after a lost answer finds the rule its first save stored and never replaces it (`createRule`); a
      // name tried again after it failed reads the stored rule again (`recheckRule`): both go on only while the rule is
      // exactly the one submitted, so nothing is named or announced for a rule another admin changed or archived since
      const created = rowStored
        ? await recheckRule(app.tasks, org, id, submitted.spec)
        : await createRule(app.tasks, org, id, submitted.spec, allowed);
      if (created.outcome === 'changed') {
        setChanged(created.rule);
        setBusy(false);
        return;
      }
      setHeld(null);
      setStoredSpec(submitted.spec);
      rowStored = true;
      // the access is asked as the name's read and its event are sent, after the sealing (`writeRuleProfile`)
      await writeRuleProfile(app.tasks, org, id, submitted.name, submitted.description, allowed);
      onSaved(submitted.name);
    } catch (error) {
      // the access went during the save: the next request was not sent, so nothing of it failed; the dialog stays as the
      // save left it (a held submission held, a stored rule stored) until the access is back
      if (error instanceof AccessLost) {
        setBusy(false);
        return;
      }
      // a refusal of the hub stored nothing; any other failure of the creation may have stored it, so the submission is
      // held as it is (a refused name keeps the stored rule's fields as before)
      if (!rowStored && !(error instanceof HubError && error.status >= 400 && error.status < 500)) setHeld(submitted);
      setFailure({ code: writeCode(error), stored: rowStored });
      setBusy(false);
    }
  };
  return (
    <Sheet
      title={t(topic === null ? 'automation.new.title-org' : 'automation.new.title-topic')}
      testId="automation.new"
      busy={busy}
      onClose={() => onClose(wrote)}
    >
      <form
        className="flex min-w-0 flex-col gap-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy && changed === null) void save();
        }}
        data-testid="automation.new.form"
      >
        <fieldset className="flex min-w-0 flex-col gap-2" disabled={fixed || stored}>
          <legend className="mb-1 text-sm font-medium text-theme-text">{t('automation.new.template')}</legend>
          {templates.map((template, index) => {
            const shown = templateWords(t, words, template);
            return (
              <label
                key={template.template}
                className="flex min-h-11 min-w-0 items-start gap-2 text-sm text-theme-text"
                data-testid="automation.new.choice"
                data-template={template.template}
              >
                <input
                  type="radio"
                  name={`${id}-template`}
                  className="mt-1 h-4 w-4 shrink-0"
                  checked={chosen === index}
                  onChange={() => choose(index)}
                />
                <span className="flex min-w-0 flex-col">
                  <span className="font-medium">{shown.name}</span>
                  <span className="text-theme-text-body">{shown.what}</span>
                </span>
              </label>
            );
          })}
        </fieldset>
        {stored && changed === null && (
          <p className="text-sm text-theme-text-body" data-testid="automation.new.stored">
            {t('automation.new.stored')}
          </p>
        )}
        <ProfileFields
          id={id}
          name={name}
          description={description}
          busy={fixed}
          invalid={invalid}
          onName={(text) => {
            setNamed(true);
            setName(text);
          }}
          onDescription={setDescription}
        />
        <label className="flex min-h-11 items-center gap-2 text-sm text-theme-text">
          <input
            type="checkbox"
            className="h-4 w-4"
            checked={enabled}
            disabled={fixed || stored}
            onChange={(event) => setEnabled(event.target.checked)}
            data-testid="automation.new.enabled"
          />
          {t('automation.new.enabled')}
        </label>
        <p className="text-sm text-theme-text-body">{t('automation.new.rights')}</p>
        {busy && (
          <p className="text-sm text-theme-text-body" role="status" data-testid="automation.new.saving">
            {t('automation.dialog.saving')}
          </p>
        )}
        {failure !== null && (
          <p
            className="text-sm text-theme-danger-text"
            role="alert"
            data-testid="automation.new.failed"
            data-code={failure.code}
          >
            {/* a new rule's name is its first event: no newest event of it can be locked here */}
            {t(failure.stored ? 'automation.new.name-failed' : 'automation.new.failed', {
              reason: reason(failure.code),
            })}
          </p>
        )}
        {held !== null && changed === null && (
          <p className="text-sm text-theme-text-body" data-testid="automation.new.held">
            {t('automation.new.held')}
          </p>
        )}
        {!access && changed === null && (
          <p className="text-sm text-theme-text-body" role="status" data-testid="automation.new.no-access">
            {t('automation.new.no-access')}
          </p>
        )}
        {changed !== null && (
          <p className="text-sm text-theme-text-body" role="status" data-testid="automation.new.changed">
            {t('automation.new.changed')}{' '}
            <Link to={rulePath(org, changed.id)} className="text-blue-800 underline">
              {t('automation.new.changed-link')}
            </Link>
          </p>
        )}
        <DialogActions>
          <button
            type="button"
            className={DIALOG_BUTTON}
            disabled={busy}
            onClick={() => onClose(wrote)}
            data-testid="automation.new.cancel"
          >
            {t(changed !== null ? 'automation.dialog.close' : 'automation.dialog.cancel')}
          </button>
          {changed === null && (
            <button type="submit" className={PRIMARY} aria-disabled={busy || !access} data-testid="automation.new.save">
              {t(held !== null ? 'automation.retry' : 'automation.new.save')}
            </button>
          )}
        </DialogActions>
      </form>
    </Sheet>
  );
}

/** The dialog of a stored rule's name and description: it writes the sealed profile only. */
export function ProfileDialog({
  org,
  rule,
  profile,
  onClose,
  onSaved,
}: {
  readonly org: string;
  readonly rule: string;
  readonly profile: RuleProfile | undefined;
  readonly onClose: () => void;
  readonly onSaved: (label: string) => void;
}) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [name, setName] = useState(profile?.kind === 'named' ? profile.name : '');
  const [description, setDescription] = useState(profile?.kind === 'named' ? (profile.description ?? '') : '');
  const [busy, setBusy] = useState(false);
  const [invalid, setInvalid] = useState<'name' | 'description' | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  // the page closes the dialog once the rule is no longer editable (the scope or the admin right lost): a closed dialog
  // sends no further request of its save
  const allowed = useStillAllowed(true);
  const save = async () => {
    const found = checked(name, description);
    if ('invalid' in found) {
      setInvalid(found.invalid);
      return;
    }
    setInvalid(null);
    setBusy(true);
    setFailure(null);
    try {
      await writeRuleProfile(app.tasks, org, rule, found.name, found.description, allowed);
      onSaved(found.name);
    } catch (error) {
      if (error instanceof AccessLost) return;
      setFailure(writeCode(error));
      setBusy(false);
    }
  };
  return (
    <Sheet title={t('automation.profile.title')} testId="automation.profile" busy={busy} onClose={onClose}>
      <form
        className="flex min-w-0 flex-col gap-6"
        onSubmit={(event) => {
          event.preventDefault();
          if (!busy) void save();
        }}
        data-testid="automation.profile.form"
      >
        <ProfileFields
          id={`${rule}-profile`}
          name={name}
          description={description}
          busy={busy}
          invalid={invalid}
          onName={setName}
          onDescription={setDescription}
        />
        {busy && (
          <p className="text-sm text-theme-text-body" role="status" data-testid="automation.profile.saving">
            {t('automation.dialog.saving')}
          </p>
        )}
        {failure !== null && (
          <p
            className="text-sm text-theme-danger-text"
            role="alert"
            data-testid="automation.profile.failed"
            data-code={failure}
          >
            {failure === NAME_LOCKED
              ? t('automation.dialog.name-locked')
              : t('automation.profile.failed', { reason: reason(failure) })}
          </p>
        )}
        <DialogActions>
          <button
            type="button"
            className={DIALOG_BUTTON}
            disabled={busy}
            onClick={onClose}
            data-testid="automation.profile.cancel"
          >
            {t('automation.dialog.cancel')}
          </button>
          <button type="submit" className={PRIMARY} aria-disabled={busy} data-testid="automation.profile.save">
            {t('automation.profile.save')}
          </button>
        </DialogActions>
      </form>
    </Sheet>
  );
}
