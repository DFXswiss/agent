// The texts of the area `claude` (the tab "Claude Code": Claude Code's own words and the platform's few words in its
// lines): used only by lazily loaded parts, so they are added to the catalogs when the first of them loads, not with
// the first load (06-web.md section 12.2). Import this module for its effect from every part that shows a `claude.*`
// text.
import { extendCatalogs } from '..';
import de from './claude.de.json';
import en from './claude.en.json';

extendCatalogs('claude', { de, en });
