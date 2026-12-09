// The texts of the area `countdown` (the start countdown of a session, its waiting reasons and the preparing panel,
// and the expiry of a code the user enters elsewhere, `ui/countdown/CodeExpiry`: the GitHub device code and the
// Telegram link code): used only by lazily loaded parts (task page, chat items, Claude Code view, the settings sections
// "GitHub" and "Telegram"), so they are added to the catalogs when
// the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from
// every part that shows a `countdown.*` text.
import { extendCatalogs } from '..';
import de from './countdown.de.json';
import en from './countdown.en.json';

extendCatalogs('countdown', { de, en });
