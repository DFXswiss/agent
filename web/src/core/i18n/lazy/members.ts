// The texts of the area `members` (the members page of an organization and its dialogs): used only by its lazily
// loaded screen, so they are added to the catalogs when it loads (06-web.md section 12.2). The navigation label of the
// first load is `shell.page.members`.
import { extendCatalogs } from '..';
import de from './members.de.json';
import en from './members.en.json';

extendCatalogs('members', { de, en });
