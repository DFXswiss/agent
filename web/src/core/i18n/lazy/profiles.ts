// The texts of the area `profiles` (the rights profiles of sessions: the role badge, the profile of a task and the
// section "Profiles" of the workgroup settings): used only by lazily loaded screens, so they are added to the catalogs
// when the first of them loads, not with the first load (06-web.md section 12.2). Import this module for its effect
// from every part that shows a `profiles.*` text.
import { extendCatalogs } from '..';
import de from './profiles.de.json';
import en from './profiles.en.json';

extendCatalogs('profiles', { de, en });
