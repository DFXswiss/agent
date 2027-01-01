// The texts of the area `platform-ops-sources` (the operations sources, 06-web.md section 7.7): used only by its lazily
// loaded screen, so they are added to the catalogs when it loads, not with the first load (06-web.md section 12.2).
// The label of its navigation entry, in the first load, is the area `platform-ops-sourcesnav`.
import { extendCatalogs } from '..';
import de from './platform-ops-sources.de.json';
import en from './platform-ops-sources.en.json';

extendCatalogs('platform-ops-sources', { de, en });
