// The texts of the area `platform-invites` (the platform invitations, 06-web.md section 7.4): used only by its lazily
// loaded screen, so they are added to the catalogs when it loads, not with the first load (06-web.md section 12.2).
// Import this module for its effect from every part that shows a `platform-invites.*` text; the label of its navigation
// entry, in the first load, is the area `platform-invitesnav`.
import { extendCatalogs } from '..';
import de from './platform-invites.de.json';
import en from './platform-invites.en.json';

extendCatalogs('platform-invites', { de, en });
