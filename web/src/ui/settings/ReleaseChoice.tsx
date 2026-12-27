// The release of an own credential to workgroups, shared by the mailbox (KOR-74, ADR-099 section 3; rule E-31) and the
// own GitHub connection (KONZEPT E-72 point 1B, ADR-636): checkboxes of the active workgroups of the user's
// organizations where the user has explicit access (`useReleasable`), plus the workgroups it is released to already (so
// a release the user can no longer give can still be switched off); `save` stores the chosen ones, nothing checked =
// released nowhere. Each caller brings its own texts (the mailbox texts load lazily with the mailbox screens, the
// GitHub texts with the settings section) and its test-ID prefix.
import { type ReactNode, useEffect, useMemo, useState } from 'react';
import { meOrgs } from '../../core/account/session';
import { releasableWorkgroups } from '../../core/credentials/mailboxes';
import { requestErrorCode } from '../../core/requests/client';
import { orgEntry } from '../../core/store/slices/orgs';
import { PROFILE_KINDS } from '../../core/tasks/directory';
import { pullOnce } from '../../core/tasks/pull';
import { useStore } from '../hooks/useStore';
import { useI18n } from '../i18n';
import { CheckPicker } from '../lists/CheckPicker';
import { selectDirectories } from '../screens/tasks/hooks';
import { useAppEnv } from '../shell/context';
import { PRIMARY } from './sections/credentials/DevicePicker';
import { useReason } from './sections/github/reason';

/** The workgroups the user can release to, by workgroup ID → organization. */
export function useReleasable(): ReadonlyMap<string, string> {
  const { app } = useAppEnv();
  const profile = useStore((state) => state.me.profile, app.store);
  const userId = useStore((state) => state.me.userId, app.store);
  const orgs = useStore((state) => state.orgs, app.store);
  return useMemo(() => {
    const ids = meOrgs(profile).map((item) => item.org_id);
    return new Map(releasableWorkgroups(orgs, ids, userId).map((item) => [item.wg, item.org]));
  }, [profile, userId, orgs]);
}

/** How a workgroup with its organization is named, in the caller's texts. */
export type WorkgroupFormat = (workgroup: string, org: string) => string;

/** The words a caller shows for a workgroup or organization whose name is not known. */
export interface UnknownNames {
  readonly workgroup: string;
  readonly org: string;
}

/** The names of workgroups with their organizations (the start of the ID until the names are read, or the caller's
 *  `unknown` words: an ID is never on a calm page, ADR-796 C9) - of every one of `wgs`, not only of those shown, so a
 *  search reaches each. `orgOf` names the organization of a workgroup, undefined outside the user's organizations. */
export function useWorkgroupNames(
  wgs: readonly string[],
  orgOf: (wg: string) => string | undefined,
  format: WorkgroupFormat,
  unknown?: UnknownNames,
): (wg: string) => string {
  const { app } = useAppEnv();
  const key = [...new Set(wgs.map(orgOf).filter((org) => org !== undefined))].join(',');
  // an organization's names can be read once its log is verified
  const ready = useStore(
    (state) =>
      key
        .split(',')
        .filter((org) => orgEntry(state.orgs, org).log !== null)
        .join(','),
    app.store,
  );
  useEffect(() => {
    for (const org of ready.split(',').filter((id) => id !== ''))
      pullOnce(app.tasks, org, org, { kinds: PROFILE_KINDS }).catch(() => 0);
  }, [app, ready]);
  const select = useMemo(() => selectDirectories(key), [key]);
  const directories = useStore(select, app.store);
  return (wg) => {
    const org = orgOf(wg);
    const directory = org === undefined ? undefined : directories.get(org);
    // the caller's words for a name not known (also of a workgroup outside the user's organizations), never the ID
    if (unknown !== undefined)
      return format(directory?.workgroups.get(wg) ?? unknown.workgroup, directory?.orgName ?? unknown.org);
    // a workgroup outside the user's organizations (left, or not read yet): only the start of its ID
    if (org === undefined) return wg.slice(0, 8);
    return format(directory?.workgroups.get(wg) ?? wg.slice(0, 8), directory?.orgName ?? org.slice(0, 8));
  };
}

/** One workgroup by its name (`useWorkgroupNames`). */
export function WorkgroupLabel({
  org,
  wg,
  format,
  unknown,
}: {
  readonly org: string | undefined;
  readonly wg: string;
  readonly format: WorkgroupFormat;
  readonly unknown?: UnknownNames;
}) {
  return <>{useWorkgroupNames([wg], () => org, format, unknown)(wg)}</>;
}

export interface ReleaseTexts {
  readonly label: string;
  /** How far the release reaches: a consent, so it stays in the open (C15). */
  readonly intro?: string;
  readonly none: string;
  readonly save: string;
  readonly saved: string;
  readonly failed: (reason: string) => string;
  readonly workgroup: WorkgroupFormat;
}

export function ReleaseChoice({
  wgs,
  save,
  onSaved,
  testId,
  texts,
  info,
}: {
  readonly wgs: readonly string[];
  readonly save: (chosen: readonly string[]) => Promise<void>;
  readonly onSaved?: () => void;
  readonly testId: string;
  readonly texts: ReleaseTexts;
  /** The (i) of the label. */
  readonly info?: ReactNode;
}) {
  const { t } = useI18n();
  const reason = useReason();
  const releasable = useReleasable();
  const shown = [...new Set([...releasable.keys(), ...wgs])];
  const name = useWorkgroupNames(shown, (wg) => releasable.get(wg), texts.workgroup);
  const [chosen, setChosen] = useState<readonly string[]>(wgs);
  // a release changed elsewhere (another device, "make primary", ADR-636) shows its own boxes once it is read again
  const read = wgs.join(' ');
  const [shownRead, setShownRead] = useState(read);
  if (shownRead !== read) {
    setShownRead(read);
    setChosen(wgs);
  }
  const [state, setState] = useState<{ readonly kind: 'idle' | 'saving' | 'saved' } | { kind: 'error'; code: string }>({
    kind: 'idle',
  });
  const toggle = (wg: string) =>
    setChosen((current) => (current.includes(wg) ? current.filter((other) => other !== wg) : [...current, wg]));
  const store = async () => {
    setState({ kind: 'saving' });
    try {
      await save(chosen);
      setState({ kind: 'saved' });
      onSaved?.();
    } catch (error) {
      setState({ kind: 'error', code: requestErrorCode(error) });
    }
  };
  return (
    <fieldset className="flex flex-col gap-1" data-testid={testId}>
      {/* the (i) stands beside the label's text, so the legend may wrap and the button keeps its place */}
      <legend className="flex items-center gap-x-1">
        <span>{texts.label}</span>
        {info}
      </legend>
      {texts.intro !== undefined && <p className="text-sm text-gray-700">{texts.intro}</p>}
      {shown.length === 0 && <p data-testid={`${testId}.none`}>{texts.none}</p>}
      <CheckPicker
        options={shown.map((wg) => ({ id: wg, name: name(wg) }))}
        chosen={chosen}
        onToggle={toggle}
        attributes={(wg) => ({ 'data-testid': `${testId}.wg.${wg}` })}
        testId={`${testId}.wgs`}
        label={t('lists.picker.workgroups')}
      />
      <button
        type="button"
        className={PRIMARY}
        disabled={state.kind === 'saving'}
        onClick={() => void store()}
        data-testid={`${testId}.save`}
      >
        {texts.save}
      </button>
      {state.kind === 'saved' && (
        <p role="status" data-testid={`${testId}.saved`}>
          {texts.saved}
        </p>
      )}
      {state.kind === 'error' && (
        <p role="alert" data-testid={`${testId}.failed`} data-code={state.code}>
          {texts.failed(reason(state.code))}
        </p>
      )}
    </fieldset>
  );
}
