// Sign-in and the way into the app (06-web.md section 2.4): `/app` sends an unlocked user to the last org, everyone
// else to `/login`; `/login` signs in with one passkey gesture and unlocks the identity (section 3.4). `/` is the
// public landing page (`screens/landing`).
import type { RouteObject } from 'react-router-dom';
import { LoginScreen } from './LoginScreen';
import { StartRedirect } from './StartRedirect';

// the paths are literals: the source tests of the routes (UI health views, volume gate) read them from this file
export const routes: RouteObject[] = [
  { path: '/app', element: <StartRedirect /> },
  { path: '/login', element: <LoginScreen /> },
];
