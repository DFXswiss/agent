// `node scripts/icons.mjs`: the app icons of the web app manifest (`public/icons/`, delivered by the hub as
// `/icons/<name>.png`), drawn from the D mark of `src/assets/dfx-logo.svg` (the left 208 × 170 units of the logo) on a
// white square. Rasterized with librsvg's `rsvg-convert` (Debian/Ubuntu package `librsvg2-bin`), which writes no
// timestamp, so the same logo and librsvg version give the same bytes. The PNGs are committed; run the script again
// only when the logo changes.
import { execFileSync } from 'node:child_process';
import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const WEB = join(dirname(fileURLToPath(import.meta.url)), '..');
const LOGO = join(WEB, 'src', 'assets', 'dfx-logo.svg');
const OUT = join(WEB, 'public', 'icons');

/** The D mark: the part of the logo left of the letters (logo units). */
export const MARK = { width: 208.267, height: 170.018 };

/**
 * Each icon: its file, its edge in pixels and the share of the edge the mark's width takes. A maskable icon keeps the
 * mark inside the safe zone (a circle of 80 % of the edge), so a launcher may cut any shape out of it.
 */
export const ICONS = [
  { file: 'icon-192.png', size: 192, share: 0.72 },
  { file: 'icon-512.png', size: 512, share: 0.72 },
  { file: 'icon-maskable-512.png', size: 512, share: 0.56 },
  { file: 'apple-touch-icon.png', size: 180, share: 0.66 },
];

/** The square SVG of one icon: a white background and the logo in a nested viewport that shows only the D mark. */
export function iconSvg(logo, size, share) {
  const inner = logo.replace(/^[\s\S]*?<svg\b[^>]*>/, '').replace(/<\/svg>\s*$/, '');
  const width = size * share;
  const height = (width * MARK.height) / MARK.width;
  const x = (size - width) / 2;
  const y = (size - height) / 2;
  return [
    `<svg xmlns="http://www.w3.org/2000/svg" width="${size}" height="${size}" viewBox="0 0 ${size} ${size}">`,
    `<rect width="${size}" height="${size}" fill="#ffffff"/>`,
    `<svg x="${x}" y="${y}" width="${width}" height="${height}" viewBox="0 0 ${MARK.width} ${MARK.height}">`,
    inner,
    '</svg>',
    '</svg>',
  ].join('\n');
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const logo = readFileSync(LOGO, 'utf8');
  const scratch = mkdtempSync(join(tmpdir(), 'icons-'));
  mkdirSync(OUT, { recursive: true });
  try {
    for (const { file, size, share } of ICONS) {
      const source = join(scratch, `${file}.svg`);
      writeFileSync(source, iconSvg(logo, size, share));
      execFileSync('rsvg-convert', ['--width', String(size), '--height', String(size), '-o', join(OUT, file), source]);
      console.log(`public/icons/${file} ${size}x${size}`);
    }
  } finally {
    rmSync(scratch, { recursive: true, force: true });
  }
}
