// The texts of the area `hosted` (the hosted orchestrator's start page, ADR-113): used only by the lazily loaded
// screen behind the menu entry "Orchestrator", so they are added to the catalogs when it loads, not with the first load
// (06-web.md section 12.2). The entry's label itself is `orchestratornav.nav` of the first load.
import { extendCatalogs } from '..';
import de from './hosted.de.json';
import en from './hosted.en.json';

extendCatalogs('hosted', { de, en });
