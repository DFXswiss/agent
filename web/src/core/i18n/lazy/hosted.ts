// The texts of the area `hosted` (the hosted orchestrator's start page, ADR-320): used only by the lazily loaded
// screen behind the menu entry "Orchestrator" and by the lazily loaded dialog "Make this session an orchestrator" (its
// `hosted.stop.*` and `hosted.retry`), so they are added to the catalogs when one of them loads, not with the first
// load (06-web.md section 12.2). The entry's label itself is `orchestratornav.nav` of the first load.
import { extendCatalogs } from '..';
import de from './hosted.de.json';
import en from './hosted.en.json';

extendCatalogs('hosted', { de, en });
