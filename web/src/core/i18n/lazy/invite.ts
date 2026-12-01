// Invitation and recovery-step texts are used only by lazily loaded routes. Import this module for its effect from
// every lazy boundary that can show an `invite.*` text.
import { extendCatalogs } from '..';
import de from './invite.de.json';
import en from './invite.en.json';

extendCatalogs('invite', { de, en });
