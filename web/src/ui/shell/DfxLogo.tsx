// The DFX logo of the header (06-web.md section 12.3a). It is drawn by the stylesheet (`.dfx-logo` in `index.css`), like
// the fonts: an SVG file imported from the code gets a random placeholder in the source map of the start chunk, so two
// builds would differ (`npm run build:check`, section 10.2), and inline markup would weigh on the initial JavaScript.
// `light`: white letters for a dark background (the landing page, section 2.4a).
export function DfxLogo({ label, light = false }: { readonly label: string; readonly light?: boolean }) {
  return (
    <span
      role="img"
      aria-label={label}
      className={light ? 'dfx-logo dfx-logo-light' : 'dfx-logo'}
      data-testid="shell.logo"
    />
  );
}
