// The texts of the area `starts` ("Who started whom", ADR-715): used only by the lazily loaded screen and the task's tab
// "Sessions" (`tab.*`: start times and the link to the screen), so they are added to the catalogs when one of them
// loads, not with the first load (06-web.md section 12.2). The navigation label of the first load is
// `shell.page.starts`.
import { extendCatalogs } from '..';
import de from './starts.de.json';
import en from './starts.en.json';

extendCatalogs('starts', { de, en });
