// The texts of the area `terminal` (the terminal view, the Claude Code view of a task and their loading and error
// lines, E-43): used only by lazily loaded parts, so they are added to the catalogs when the first of them loads, not
// with the first load (06-web.md section 12.2). Import this module for its effect from every part that shows a
// `terminal.*` text.
import { extendCatalogs } from '..';
import de from './terminal.de.json';
import en from './terminal.en.json';

extendCatalogs('terminal', { de, en });
