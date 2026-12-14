// The texts of the area `monitors` (the monitor block of the task page and the page "Monitors", ADR-940 P4): used only
// by lazily loaded screens, so they are added to the catalogs when the first of them loads, not with the first load
// (06-web.md section 12.2). Import this module for its effect from every part that shows a `monitors.*` text.
import { extendCatalogs } from '..';
import de from './monitors.de.json';
import en from './monitors.en.json';

extendCatalogs('monitors', { de, en });
