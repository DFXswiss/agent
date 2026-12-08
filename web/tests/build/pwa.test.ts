// The installable web app: index.html names the manifest, the theme colour and the Apple icon and meta (and still meets
// the CSP/SRI rules), the manifest describes a standalone app with its icons, every icon exists in its size as a PNG,
// the icon script draws the D mark of the logo, and the hub test server's CSP allows the manifest and the worker.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';
import { CONTENT_SECURITY_POLICY } from '../../e2e/fixtures/headers.ts';
import { htmlProblems } from '../../build/sri.ts';
import { ICONS, iconSvg, MARK } from '../../scripts/icons.mjs';
import { WEB_DIR } from '../helpers';

const read = (path: string) => readFileSync(join(WEB_DIR, path));
const manifest = JSON.parse(read('public/manifest.webmanifest').toString('utf8')) as {
  icons: { src: string; sizes: string; type: string; purpose: string }[];
  [key: string]: unknown;
};

/** Width and height from the IHDR chunk of a PNG. */
function pngSize(bytes: Buffer): [number, number] {
  expect(bytes.subarray(0, 8)).toEqual(Buffer.from([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a]));
  expect(bytes.subarray(12, 16).toString('latin1')).toBe('IHDR');
  return [bytes.readUInt32BE(16), bytes.readUInt32BE(20)];
}

describe('index.html', () => {
  const html = read('index.html').toString('utf8');

  it('names the manifest, the theme colour and the Apple web app', () => {
    expect(html).toContain('<link rel="manifest" href="/manifest.webmanifest" />');
    expect(html).toContain('<link rel="apple-touch-icon" href="/icons/apple-touch-icon.png" />');
    expect(html).toContain('<meta name="theme-color" content="#ffffff" />');
    expect(html).toContain('<meta name="apple-mobile-web-app-capable" content="yes" />');
    expect(html).toContain('<meta name="apple-mobile-web-app-title" content="DFX Agent" />');
  });

  it('meets the CSP/SRI rules with them', () => {
    const page = html.replace(/<script[^>]*><\/script>/, '');
    expect(htmlProblems(page, () => new Uint8Array())).toEqual([]);
  });
});

describe('manifest', () => {
  it('describes a standalone app of the whole origin', () => {
    expect(manifest).toMatchObject({
      id: '/',
      name: 'agent.dfx.swiss',
      start_url: '/app',
      scope: '/',
      display: 'standalone',
      background_color: '#ffffff',
      theme_color: '#ffffff',
    });
  });

  it('names every icon in its size, a maskable one included', () => {
    expect(manifest.icons.map((icon) => icon.src).sort()).toEqual(ICONS.map((icon) => `/icons/${icon.file}`).sort());
    for (const icon of manifest.icons) {
      const [width, height] = pngSize(read(`public${icon.src}`));
      expect(icon.sizes).toBe(`${width}x${height}`);
      expect(icon.type).toBe('image/png');
    }
    expect(manifest.icons.filter((icon) => icon.purpose === 'maskable')).toHaveLength(1);
    expect(manifest.icons.some((icon) => icon.sizes === '192x192')).toBe(true);
    expect(manifest.icons.some((icon) => icon.sizes === '512x512' && icon.purpose === 'any')).toBe(true);
  });
});

describe('icons', () => {
  it('have names the hub serves from /icons/', () => {
    for (const { file } of ICONS) expect(file).toMatch(/^[a-z0-9][a-z0-9-]{0,62}\.png$/);
    for (const icon of manifest.icons) expect(icon.src).toMatch(/^\/icons\/[a-z0-9][a-z0-9-]{0,62}\.png$/);
  });

  it('exist in the sizes of the script, the Apple icon 180 × 180', () => {
    for (const { file, size } of ICONS) expect(pngSize(read(`public/icons/${file}`))).toEqual([size, size]);
    expect(ICONS.find((icon) => icon.file === 'apple-touch-icon.png')?.size).toBe(180);
  });

  it('show the D mark of the logo, centred, the maskable one inside the safe zone', () => {
    const logo = read('src/assets/dfx-logo.svg').toString('utf8');
    const svg = iconSvg(logo, 512, 0.56);
    expect(svg).toContain(`viewBox="0 0 ${MARK.width} ${MARK.height}"`);
    expect(svg).toContain('fill="#ffffff"');
    expect(svg).toContain('dfxd_p0');
    expect(svg.match(/<svg\b/g)).toHaveLength(2);
    const maskable = ICONS.find((icon) => icon.file === 'icon-maskable-512.png')!;
    const width = maskable.size * maskable.share;
    const height = (width * MARK.height) / MARK.width;
    expect(Math.hypot(width, height) / 2).toBeLessThanOrEqual(maskable.size * 0.4);
  });
});

describe('hub test server', () => {
  it('allows the manifest and the worker of the own origin only', () => {
    expect(CONTENT_SECURITY_POLICY).toBe(
      "default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self'; img-src 'self' data:; " +
        "connect-src 'self'; " +
        "font-src 'self'; manifest-src 'self'; worker-src 'self'; base-uri 'none'; " +
        "form-action 'self' http://127.0.0.1:*; frame-ancestors 'none'",
    );
  });
});
