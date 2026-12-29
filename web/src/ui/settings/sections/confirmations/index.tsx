// Settings section "Confirmations" (ADR-1750 gap G1, feature `step_confirmation`): the ten newest open requests of the
// user's agents on a step of the person (`rows.tsx`), with more of them the link to their list page
// (`ConfirmationsScreen.tsx`). A calm card (06-web.md section 12.3c): there are rarely more than one or two, and none
// shows one quiet line.
import '../../../../core/i18n/lazy/confirmations';
import { STEP_CONFIRMATION } from '../../../../core/account/stepConfirmations';
import { PREVIEW } from '../../../../core/org/pages';
import { CARD_BODY } from '../../../calm/Card';
import { Info } from '../../../calm/Info';
import { Overview, OverviewList } from '../../../calm/Overview';
import type { SettingsSection } from '../../../registries/settings-sections';
import { useI18n } from '../../../i18n';
import { SectionHead } from '../../SectionHead';
import {
  confirmationAttributes,
  type ConfirmationItem,
  confirmationKey,
  ConfirmationRow,
  CONFIRMATIONS_PATH,
  ConfirmationsNotice,
  useConfirmations,
} from './rows';

export function ConfirmationsSection() {
  const { t } = useI18n();
  const { list, items, notice } = useConfirmations(PREVIEW);
  return (
    <>
      <SectionHead
        id="confirmations"
        title={t('confirmations.title')}
        info={
          <Info topic={t('confirmations.title')} testId="confirmations.info">
            {t('confirmations.explain')}
          </Info>
        }
      />
      <div className={CARD_BODY} data-testid="confirmations.section">
        {list.rows !== null && items.length === 0 && (
          <p className="text-sm text-gray-500" data-testid="confirmations.none">
            {t('confirmations.none')}
          </p>
        )}
        {items.length > 0 && (
          <Overview total={list.total} more={list.more} allTo={CONFIRMATIONS_PATH} testId="confirmations.first">
            <OverviewList<ConfirmationItem>
              items={items}
              getKey={confirmationKey}
              Row={ConfirmationRow}
              label={t('confirmations.title')}
              rowAttributes={confirmationAttributes}
              testId="confirmations.list"
            />
          </Overview>
        )}
        <ConfirmationsNotice text={notice} list={list} />
      </div>
    </>
  );
}

export const section: SettingsSection = {
  id: 'confirmations',
  page: 'account',
  order: 13,
  titleKey: 'confirmations.title',
  feature: STEP_CONFIRMATION,
  ownHead: true,
  Component: ConfirmationsSection,
};
