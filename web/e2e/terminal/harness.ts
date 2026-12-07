// The page of the browser terminal's end-to-end test (tests/platform/hub/stream/test_browser_terminal_e2e.py): the
// web client's own parts in a real browser, served by the real hub under its headers - the key of the connection
// (`core/ssh/key.ts`), the joined screen and connection (`ui/terminal/session.ts`: xterm.js, the tunnel's records, the
// SSH client) from the device's grant on (`attachGranted`). The test stands in for the signed-in app around them: it
// reads the public line the page made, sends the sealed device request as the person, and hands the device's grant
// and the signed upgrade to the page with the DOM event `terminal-grant`. What the test reads back are data
// attributes of `body`, never window globals: the public line, whether the private key can be read out, the state of
// the connection, the size of the screen and the text of its rows (read from xterm's buffer; the canvas has no text).
// types only: these slices declare the state the request modules behind `attach.ts` are typed against
import type {} from '../../src/core/store/slices/me';
import type {} from '../../src/core/store/slices/orgs';
import type {} from '../../src/core/store/slices/requests';
import { connectionKey } from '../../src/core/ssh/key';
import { attachGranted, type TunnelSocket } from '../../src/core/terminal/attach';
import { terminalSession } from '../../src/ui/terminal/session';
import './harness.css';

interface Grant {
  readonly session: string;
  readonly requestId: string;
  readonly tunnelKey: string;
  readonly hostKey: string;
  readonly protocols: string[];
}

const body = document.body;
const key = await connectionKey();
body.dataset.publicKey = key.line;
body.dataset.extractable = String(key.privateKey.extractable);
body.dataset.exported = await crypto.subtle.exportKey('pkcs8', key.privateKey).then(
  () => 'yes',
  () => 'no',
);

document.addEventListener('terminal-grant', (event) => {
  const grant = (event as CustomEvent<Grant>).detail;
  const { screen } = terminalSession(
    document.getElementById('screen')!,
    (size, handlers) =>
      attachGranted(
        {
          client: { upgradeProtocols: () => Promise.resolve(grant.protocols) },
          socket: (url, protocols) => new WebSocket(url, protocols) as unknown as TunnelSocket,
          origin: location.origin.replace(/^http/, 'ws'),
        },
        { session: grant.session, ...size },
        handlers,
        { requestId: grant.requestId, key, tunnelKey: grant.tunnelKey, hostKey: grant.hostKey },
      ),
    (state) => {
      body.dataset.step = state.step;
      body.dataset.access = state.step === 'attached' ? state.access : '';
      body.dataset.reason = state.step === 'ended' ? state.reason : '';
    },
    () => undefined, // the page has no controls to leave the screen for
  );
  const { terminal } = screen;
  const show = (): void => {
    const buffer = terminal.buffer.active;
    const rows = Array.from(
      { length: terminal.rows },
      (_, row) => buffer.getLine(buffer.viewportY + row)?.translateToString(true) ?? '',
    );
    body.dataset.rows = rows.join('\n');
    body.dataset.size = `${terminal.cols}x${terminal.rows}`;
    body.dataset.canvases = String(document.querySelectorAll('#screen canvas').length);
  };
  terminal.onRender(show);
  terminal.onResize(show);
  show();
});
body.dataset.ready = '1';
