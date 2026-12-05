// The release of the own GitHub connection to workgroups (KONZEPT E-58 point 1B, ADR-636): the agents of the user's
// tasks act with the connection only in the workgroups checked here, like a released mailbox. Checkboxes of the
// active workgroups of the user's organizations where the user has explicit access (`useReleasable`), plus the
// workgroups it is released to already (so a release the user can no longer give can still be switched off). Saved
// sealed in the record (`releaseGithub`); nothing checked = it acts for no task.
import { useState } from 'react';
import { releaseGithub } from '../../../../core/github/release';
import { requestErrorCode } from '../../../../core/requests/client';
import { orgEntry } from '../../../../core/store/slices/orgs';
import { useStore } from '../../../hooks/useStore';
import { useI18n } from '../../../i18n';
import { useDirectory } from '../../../screens/tasks/hooks';
import { useAppEnv } from '../../../shell/context';
import { PRIMARY } from '../credentials/DevicePicker';
import { useReleasable } from '../mailboxes/Release';
import { useReason } from './reason';

/** A workgroup with its organization by their names (the start of the ID until the names are read). */
function Workgroup({ org, wg }: { readonly org: string | undefined; readonly wg: string }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const known = org ?? '';
  const verified = useStore((state) => orgEntry(state.orgs, known).log !== null, app.store);
  const directory = useDirectory(known, verified);
  if (org === undefined) return <>{wg.slice(0, 8)}</>;
  const workgroup = directory.workgroups.get(wg) ?? wg.slice(0, 8);
  return <>{t('github.release.workgroup', { workgroup, org: directory.orgName ?? org.slice(0, 8) })}</>;
}

export function GithubRelease({ wgs }: { readonly wgs: readonly string[] }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const releasable = useReleasable();
  const shown = [...new Set([...releasable.keys(), ...wgs])];
  const [chosen, setChosen] = useState<readonly string[]>(wgs);
  const [state, setState] = useState<{ readonly kind: 'idle' | 'saving' | 'saved' } | { kind: 'error'; code: string }>({
    kind: 'idle',
  });
  const toggle = (wg: string) =>
    setChosen((current) => (current.includes(wg) ? current.filter((other) => other !== wg) : [...current, wg]));
  const save = async () => {
    setState({ kind: 'saving' });
    try {
      await releaseGithub(app.tasks, chosen);
      setState({ kind: 'saved' });
    } catch (error) {
      setState({ kind: 'error', code: requestErrorCode(error) });
    }
  };
  return (
    <fieldset className="flex flex-col gap-1" data-testid="github.release">
      <legend>{t('github.release.label')}</legend>
      <p className="text-sm text-gray-700">{t('github.release.intro')}</p>
      {shown.length === 0 && <p data-testid="github.release.none">{t('github.release.none')}</p>}
      {shown.map((wg) => (
        <label key={wg} className="flex min-h-11 items-center gap-2">
          <input
            type="checkbox"
            checked={chosen.includes(wg)}
            onChange={() => toggle(wg)}
            data-testid={`github.release.wg.${wg}`}
          />
          <Workgroup org={releasable.get(wg)} wg={wg} />
        </label>
      ))}
      <button
        type="button"
        className={PRIMARY}
        disabled={state.kind === 'saving'}
        onClick={() => void save()}
        data-testid="github.release.save"
      >
        {t('github.release.save')}
      </button>
      {state.kind === 'saved' && (
        <p role="status" data-testid="github.release.saved">
          {t('github.release.saved')}
        </p>
      )}
      {state.kind === 'error' && (
        <p role="alert" data-testid="github.release.failed" data-code={state.code}>
          {t('github.release.failed', { reason: reason(state.code) })}
        </p>
      )}
    </fieldset>
  );
}
