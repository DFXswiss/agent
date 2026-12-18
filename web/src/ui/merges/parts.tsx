// Shared pieces of the merge views: the name of a person (calm pages C9) and the line of a failed change with the
// words of the reason the hub named.
import { mergeErrorReason } from '../../core/merges/api';
import { reasonKey } from '../../core/merges/model';
import { requestErrorCode } from '../../core/requests/client';
import { NameWithId } from '../calm/NameWithId';
import { useI18n } from '../i18n';
import { knownPersonName } from '../names/names';
import { useDirectory } from '../screens/tasks/hooks';
import '../../core/i18n/lazy/merge';

/** A failed change of the merge settings: its code and the words of the reason the hub named (such as
 *  `not_merge_manager`), else the general words. */
export interface ChangeFailure {
  readonly code: string;
  readonly text: string;
}

export const changeFailure = (caught: unknown): ChangeFailure => {
  const reason = mergeErrorReason(caught);
  return { code: requestErrorCode(caught), text: reason === null ? 'merge.failed' : reasonKey(reason) };
};

/** The line of a failed change (`role=alert`), with its code for support. */
export function ChangeFailed({ failure, testId }: { readonly failure: ChangeFailure; readonly testId: string }) {
  const { t } = useI18n();
  return (
    <p role="alert" className="text-sm text-red-800" data-testid={testId} data-code={failure.code}>
      {t(failure.text)}
    </p>
  );
}

/** The name of a person, or the words for one whose name the browser does not know (calm pages C9: never the bare
 *  ID); the ID only on demand, behind the shared copy control. */
export function PersonName({
  org,
  id,
  testId,
}: {
  readonly org: string;
  readonly id: string;
  readonly testId: string;
}) {
  const { t } = useI18n();
  const directory = useDirectory(org, true);
  const known = knownPersonName(t, directory, id);
  if (known !== undefined) return <span data-testid={testId}>{known}</span>;
  return <NameWithId name={t('names.person.unknown')} id={id} testId={testId} />;
}
