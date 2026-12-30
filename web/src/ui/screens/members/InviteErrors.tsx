// What failed on a list of invitations (`usePagedList`): the last revocation, whose reason stands until the next one,
// and apart from it the read of the list, which says why and offers "Try again" (`ListFailed`). Reading the list again
// never repeats a revocation, so the button belongs to the read alone.
import { ListFailed } from '../../calm/ReadState';
import { useI18n } from '../../i18n';
import type { PagedList } from './usePagedList';

export function InviteErrors(props: {
  /** The code of the last failed revocation, null while none failed. */
  readonly failed: string | null;
  readonly list: Pick<PagedList<unknown>, 'code' | 'reload'>;
  /** The prefix of the test IDs: `.revoke-error`, `.error` and `.error.retry`. */
  readonly testId: string;
}) {
  const { failed, list, testId } = props;
  const { error } = useI18n();
  if (failed === null && list.code === null) return null;
  return (
    <div className="flex min-w-0 flex-col gap-2 px-4 pb-2">
      {failed !== null && (
        <p role="alert" className="text-sm text-red-800" data-testid={`${testId}.revoke-error`} data-code={failed}>
          {error(failed).title}
        </p>
      )}
      <ListFailed code={list.code} reload={list.reload} testId={`${testId}.error`} />
    </div>
  );
}
