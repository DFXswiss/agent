// Settings section "Security activity" (11-agent-access.md section 5.3): the account's audit, newest first, with the
// agent that acted marked - its own card at the end of the page "Account" (the DFX Work design keeps the card
// "Connected agents" to its table).
import '../../../../core/i18n/lazy/agents';
import type { SettingsSection } from '../../../registries/settings-sections';
import { SecurityActivity } from '../agents/SecurityActivity';

export const section: SettingsSection = {
  id: 'activity',
  page: 'account',
  order: 25,
  titleKey: 'agents.activity.title',
  Component: SecurityActivity,
};
