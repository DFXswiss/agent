// The organization's skill source (ADR-433 section 6), route `/o/:org/skills`: a page of the category "Organization"
// (ADR-642), formerly the settings section `/settings#org-skills`, which leads here.
import type { RouteObject } from 'react-router-dom';
import { lazyScreen } from '../../lazy/screen';

const OrgSkillsPage = lazyScreen(() => import('../../settings/SettingsScreen'), 'OrgSkillsPage');

export const routes: RouteObject[] = [{ path: '/o/:org/skills', element: <OrgSkillsPage /> }];
