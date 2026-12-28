// Navigation entry of the home screen (06-web.md section 12.1: Home first) with the badge of the tasks that wait for
// the user's decision (section 4.0, KOR-39).
import '../../../core/i18n/lazy/home';
import type { NavEntry } from '../../nav';
import { AttentionBadge } from './Badge';

export const nav: NavEntry[] = [
  {
    id: 'home',
    order: 10,
    to: '/o/:org',
    labelKey: 'home.nav',
    Badge: AttentionBadge,
    // the sub-pages with every task of one situation and with every person of "By person" (ADR-796), and below them the
    // other organizations with tasks of a situation and every open main agent of one person
    also: [
      '/o/:org/situation',
      '/o/:org/situation/organizations',
      '/o/:org/people',
      '/o/:org/people/:person',
      '/o/:org/deploys',
      '/o/:org/github-quota',
    ],
  },
];
