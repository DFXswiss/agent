// The texts of the Codex task selector and OpenAI device compatibility are used only by lazily loaded screens, so
// they are added when the first of those screens loads, not with the first load (06-web.md section 12.2).
import { extendCatalogs } from '..';
import de from './openai.de.json';
import en from './openai.en.json';

extendCatalogs('openai', { de, en });
