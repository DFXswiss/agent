// The section "Passkeys" of the page "Account" (06-web.md section 3.6): the ten newest passkeys as the card table of the
// DFX Work design (`rows.tsx`), and with more of them the link to their list page (`PasskeysScreen.tsx`).
import '../../../../core/i18n/lazy/lists';
import { PREVIEW } from '../../../../core/org/pages';
import { Overview } from '../../../calm/Overview';
import { ResponsiveTable } from '../../../calm/ResponsiveTable';
import { useI18n } from '../../../i18n';
import { passkeyAttributes, passkeyKey, PASSKEYS_PATH, usePasskeys } from './rows';

export function PasskeyList() {
  const { t } = useI18n();
  const { list, columns, notice, dialog } = usePasskeys(PREVIEW);
  const { rows, total, more, code } = list;
  return (
    <div className="flex min-w-0 flex-col gap-4">
      {rows === null ? (
        code === null && (
          <p className="text-sm text-gray-600" role="status" data-testid="passkeys.loading">
            {t('lists.loading')}
          </p>
        )
      ) : (
        // the hub counts the passkeys to their end
        <Overview total={total} bound={Infinity} more={more} allTo={PASSKEYS_PATH} testId="passkeys.first">
          {/* the card table spans the card's width as the design's tables in a card do */}
          <div className="-mx-4 min-w-0" data-testid="passkeys.list">
            <ResponsiveTable
              label={t('passkeys.title')}
              columns={columns}
              rows={rows}
              getKey={passkeyKey}
              rowAttributes={passkeyAttributes}
              testId="passkeys.table"
            />
          </div>
        </Overview>
      )}
      {total === 1 && (
        <p className="text-sm text-gray-700" data-testid="passkeys.last">
          {t('passkeys.last')}
        </p>
      )}
      {notice}
      {dialog}
    </div>
  );
}
