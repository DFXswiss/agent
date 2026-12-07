// The texts of the area `terminal` (the session's Claude Code in the browser, KONZEPT E-56 change of 2026-12-04): used
// only by the lazily loaded session screen and its terminal view, so they are added to the catalogs when the first of
// them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from every part that
// shows a `terminal.*` text.
import { extendCatalogs } from '..';
import de from './terminal.de.json';
import en from './terminal.en.json';

extendCatalogs('terminal', { de, en });
