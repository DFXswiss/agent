// The public landing page (06-web.md section 2.4a, KONZEPT E-42), route `/` (anonymous). Its code and texts are a chunk
// of their own (`build/chunks.ts`): a first visit loads the first load and this chunk, not the screens of the app.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const LandingScreen = lazyScreen(() => import('./LandingScreen'), 'LandingScreen');

export const routes: RouteObject[] = [{ path: '/', element: <LandingScreen /> }];
