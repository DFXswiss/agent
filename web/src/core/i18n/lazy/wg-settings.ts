// The texts of the area `wg-settings` (the settings of a workgroup: defaults, profiles, merge rules, GitHub default):
// used only by lazily loaded screens, so they are added to the catalogs when the first of them loads, not with the
// first load (06-web.md section 12.2). Import this module for its effect from every part that shows a
// `wg-settings.*` text.
import { extendCatalogs } from '..';
import de from './wg-settings.de.json';
import en from './wg-settings.en.json';

extendCatalogs('wg-settings', { de, en });
