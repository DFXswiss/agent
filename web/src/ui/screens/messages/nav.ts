// Navigation entry of the direct messages (ADR-1050): a page of the category "Organization" next to the members,
// with the conversations below it; hidden while the hub has the feature `direct_messages` off.
import { directMessagesOff } from '../../../core/work/features';
import type { NavEntry } from '../../nav';

export const nav: NavEntry[] = [
  {
    id: 'messages',
    order: 60.5,
    to: '/o/:org/messages',
    labelKey: 'messages.nav',
    category: 'org',
    nested: true,
    hidden: directMessagesOff,
  },
];
