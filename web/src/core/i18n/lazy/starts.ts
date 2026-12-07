// The texts of the area `starts` ("Who started whom", ADR-715): used only by the lazily loaded screen, so they are
// added to the catalogs when it loads, not with the first load (06-web.md section 12.2). The navigation label of the
// first load is the area `startsnav`.
import { extendCatalogs } from '..';
import de from './starts.de.json';
import en from './starts.en.json';

extendCatalogs('starts', { de, en });
