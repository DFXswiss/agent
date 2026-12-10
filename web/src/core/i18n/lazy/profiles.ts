// The texts of the area `profiles` (rights profiles: the role badge of a session, the profile of a task and the profiles
// of a workgroup's settings, ADR-094): used only by lazily loaded screens, so they are added to the catalogs when one of
// them loads, not with the first load (06-web.md section 12.2). Import this module for its effect from every part that
// shows a `profiles.*` text.
import { extendCatalogs } from '..';
import de from './profiles.de.json';
import en from './profiles.en.json';

extendCatalogs('profiles', { de, en });
