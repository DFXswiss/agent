// The texts of the area `vault-view` (the view of the settings section "Agent vault", ADR-904 stage S1e): used only by
// the lazily loaded view, so they are added to the catalogs when it loads, not with the first load (06-web.md section
// 12.2). The section's title stays in the area `vault` of the first load.
import { extendCatalogs } from '..';
import de from './vault-view.de.json';
import en from './vault-view.en.json';

extendCatalogs('vault-view', { de, en });
