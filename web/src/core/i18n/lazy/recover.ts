// The texts of the area `recover` (the recovery screen `/recover`: the code, the new passkey, the unlock and the new
// recovery code): used only by the lazily loaded recovery screen, so they are added to the catalogs when it loads, not
// with the first load (06-web.md section 12.2). The link to it on the sign-in page, in the first load, is the area
// `recover-shell`.
import { extendCatalogs } from '..';
import de from './recover.de.json';
import en from './recover.en.json';

extendCatalogs('recover', { de, en });
