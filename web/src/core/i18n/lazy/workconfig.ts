// The texts of the area `workconfig` (the organization's configuration of work management, ADR-906 sections 1, 2 and
// 10; work package WM-19a): used only by the lazily loaded pages of the issue types and the resolutions, so they are
// added to the catalogs when the first of them loads (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `workconfig.*` text.
import { extendCatalogs } from '..';
import de from './workconfig.de.json';
import en from './workconfig.en.json';

extendCatalogs('workconfig', { de, en });
