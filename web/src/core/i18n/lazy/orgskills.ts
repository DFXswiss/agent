// The texts of the area `orgskills` (the settings section "Organization skills", ADR-433 section 6): used only by the
// section, which the lazily loaded settings screen renders, so they are added to the catalogs when it loads, not with the
// first load (06-web.md section 12.2). The section's title stays in the area `settings` of the first load (navigation).
import { extendCatalogs } from '..';
import de from './orgskills.de.json';
import en from './orgskills.en.json';

extendCatalogs('orgskills', { de, en });
