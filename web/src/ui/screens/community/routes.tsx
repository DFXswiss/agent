// The community (14-community.md section 6), route `/community` (no org in the path, right `user`), and the full list of
// its muted users (`/community/mutes`, right `moderator`). Loaded lazily (06-web.md section 12.2).
import type { RouteObject } from 'react-router-dom';

export const routes: RouteObject[] = [
  {
    path: '/community',
    lazy: () => import('./CommunityScreen').then((module) => ({ Component: module.CommunityScreen })),
  },
  {
    path: '/community/mutes',
    lazy: () => import('./MutesScreen').then((module) => ({ Component: module.MutesScreen })),
  },
];
