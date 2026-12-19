// The texts of the area `watching` (watchers, mentions, time tracking and the notification preferences of work
// management, ADR-906 section 9; WM-17): used only by lazily loaded parts, so they are added to the catalogs when the
// first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from every
// part that shows a `watching.*` text.
import { extendCatalogs } from '..';
import de from './watching.de.json';
import en from './watching.en.json';

extendCatalogs('watching', { de, en });
