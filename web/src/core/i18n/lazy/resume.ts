// The texts of the area `resume` (how a session continued after a restart or a failed device): used only by the
// lazily loaded task page, so they are added to the catalogs when it loads, not with the first load (06-web.md
// section 12.2). Import this module for its effect from every part that shows a `resume.*` text.
import { extendCatalogs } from '..';
import de from './resume.de.json';
import en from './resume.en.json';

extendCatalogs('resume', { de, en });
