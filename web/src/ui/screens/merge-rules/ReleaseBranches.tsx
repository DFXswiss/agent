// The release branches of an organization on the page of when the hub merges (ADR-3800, amendment of 2026-12-29): the
// card reads them with every visit (`GET /v1/orgs/{org}/release-branches`); an admin saves the whole list from one line
// of names (`PUT`), a member reads it. Without a stored setting the card says that every branch counts as one. An empty
// list is saved only with its own check mark, as the command asks for `--none`.
import { useCallback, useEffect, useId, useState } from 'react';
import '../../../core/i18n/lazy/repos';
import { loadReleaseBranches, type ReleaseBranches, saveReleaseBranches } from '../../../core/repos/releaseBranches';
import { requestErrorCode } from '../../../core/requests/client';
import { Card, CARD_BODY, CARD_FORM, FORM_FIELD, FORM_LABEL } from '../../calm/Card';
import { Info } from '../../calm/Info';
import { TimeLabel } from '../../calm/TimeLabel';
import { useI18n } from '../../i18n';
import { useReason } from '../../settings/sections/github/reason';
import { useAppEnv } from '../../shell/context';
import { BUTTON, PRIMARY } from '../members/ActionDialog';

type Read =
  | { readonly status: 'loading' }
  | { readonly status: 'ready'; readonly value: ReleaseBranches }
  | { readonly status: 'error'; readonly code: string };

const LOADING: Read = { status: 'loading' };

const joined = (value: ReleaseBranches): string => (value.branches ?? []).join(', ');

/** The names of the line, parted by commas or spaces. */
const namesOf = (line: string): string[] => line.split(/[\s,]+/).filter((name) => name !== '');

interface FormProps {
  readonly org: string;
  readonly value: ReleaseBranches;
  readonly put: (value: ReleaseBranches) => void;
}

function BranchesForm({ org, value, put }: FormProps) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const id = useId();
  const [line, setLine] = useState(joined(value));
  const [busy, setBusy] = useState(false);
  const [saved, setSaved] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const [none, setNone] = useState(false);
  const names = namesOf(line);
  const unsaid = names.length === 0 && !none;
  const save = async () => {
    if (unsaid) return;
    setBusy(true);
    setFailed(null);
    setSaved(false);
    try {
      const stored = await saveReleaseBranches(app.tasks, org, names);
      put(stored);
      setLine(joined(stored));
      setNone(false);
      setSaved(true);
    } catch (error) {
      setFailed(requestErrorCode(error));
    } finally {
      setBusy(false);
    }
  };
  return (
    <form
      className={CARD_FORM}
      onSubmit={(event) => {
        event.preventDefault();
        void save();
      }}
      data-testid="release-branches.form"
    >
      <div className={FORM_LABEL}>
        <label htmlFor={`${id}-names`}>{t('repos.releases.field')}</label>
        <input
          id={`${id}-names`}
          className={FORM_FIELD}
          value={line}
          disabled={busy}
          autoCapitalize="none"
          spellCheck={false}
          onChange={(event) => {
            setLine(event.target.value);
            setNone(false);
            setSaved(false);
          }}
          data-testid="release-branches.names"
        />
      </div>
      {names.length === 0 && (
        <label className="flex min-h-11 items-center gap-2 text-sm">
          <input
            type="checkbox"
            className="h-5 w-5"
            checked={none}
            disabled={busy}
            onChange={(event) => setNone(event.target.checked)}
            data-testid="release-branches.empty"
          />
          <span>{t('repos.releases.empty')}</span>
        </label>
      )}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className={PRIMARY} disabled={busy || unsaid} data-testid="release-branches.save">
          {t('repos.setting.save')}
        </button>
      </div>
      {saved && (
        <p className="text-sm text-gray-700" role="status" data-testid="release-branches.saved">
          {t('repos.releases.saved')}
        </p>
      )}
      {failed !== null && (
        <p className="text-sm text-red-800" role="alert" data-testid="release-branches.failed" data-code={failed}>
          {t('repos.setting.failed', { error: reason(failed) })}
        </p>
      )}
    </form>
  );
}

/** What is stored: the names, that there are none, or that the setting is missing. */
function Stored({ value }: { readonly value: ReleaseBranches }) {
  const { t } = useI18n();
  if (value.branches === null || value.setAt === null)
    return (
      <p className="text-sm text-red-800" data-testid="release-branches.missing">
        {t('repos.releases.missing')}
      </p>
    );
  return (
    <div className="flex min-w-0 flex-col gap-1 text-sm text-gray-700">
      {value.branches.length === 0 ? (
        <p data-testid="release-branches.none">{t('repos.releases.none')}</p>
      ) : (
        <p className="font-medium text-gray-900 [overflow-wrap:anywhere]" data-testid="release-branches.stored">
          {joined(value)}
        </p>
      )}
      <p className="text-xs text-gray-600">
        {t('repos.setting.stored')} <TimeLabel at={Date.parse(value.setAt)} testId="release-branches.set-at" />
      </p>
    </div>
  );
}

/** The card (module comment). `admin`: the reader is an admin of the organization. */
export function ReleaseBranchesCard({ org, admin }: { readonly org: string; readonly admin: boolean }) {
  const { app } = useAppEnv();
  const { t } = useI18n();
  const reason = useReason();
  const [kept, setKept] = useState<{ readonly org: string; readonly value: Read } | null>(null);
  const [round, setRound] = useState(0);
  useEffect(() => {
    let live = true;
    loadReleaseBranches(app.tasks, org).then(
      (value) => live && setKept({ org, value: { status: 'ready', value } }),
      (error: unknown) => live && setKept({ org, value: { status: 'error', code: requestErrorCode(error) } }),
    );
    return () => {
      live = false;
    };
  }, [app, org, round]);
  // the answer of a save that ends after the switch to another organization leaves what is kept of that one
  const put = useCallback(
    (value: ReleaseBranches) =>
      setKept((current) => (current?.org === org ? { org, value: { status: 'ready', value } } : current)),
    [org],
  );
  const read = kept?.org === org ? kept.value : LOADING;
  return (
    <Card
      title={t('repos.releases.title')}
      info={
        <Info topic={t('repos.releases.title')} testId="release-branches.info">
          {t('repos.releases.intro')}
        </Info>
      }
      headBelow={16}
      testId="release-branches.card"
    >
      <div className={CARD_BODY}>
        {read.status === 'loading' && (
          <p className="text-sm text-gray-600" data-testid="release-branches.loading">
            {t('repos.setting.loading')}
          </p>
        )}
        {read.status === 'error' && (
          <div className="flex flex-col items-start gap-2">
            <p
              className="text-sm text-red-800"
              role="alert"
              data-testid="release-branches.load-failed"
              data-code={read.code}
            >
              {t('repos.setting.load-failed', { error: reason(read.code) })}
            </p>
            <button
              type="button"
              className={BUTTON}
              onClick={() => {
                setKept(null);
                setRound((n) => n + 1);
              }}
              data-testid="release-branches.reload"
            >
              {t('repos.setting.reload')}
            </button>
          </div>
        )}
        {read.status === 'ready' && (
          <>
            <Stored value={read.value} />
            {admin ? (
              <BranchesForm key={org} org={org} value={read.value} put={put} />
            ) : (
              <p className="text-sm text-gray-700" data-testid="release-branches.readonly">
                {t('repos.releases.readonly')}
              </p>
            )}
          </>
        )}
      </div>
    </Card>
  );
}
