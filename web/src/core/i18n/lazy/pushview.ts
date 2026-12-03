// The texts of the area `pushview` (the view of the settings section "Push notifications"): used only by the lazily
// loaded view, so they are added to the catalogs when it loads, not with the first load (06-web.md section 12.2). The
// section's title stays in the area `push` of the first load.
import { extendCatalogs } from '..';
import de from './pushview.de.json';
import en from './pushview.en.json';

extendCatalogs('pushview', { de, en });
