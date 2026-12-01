// The DFX logo of the shell (06-web.md section 12.3a). It is drawn by the stylesheet (`.dw-logo` in `index.css`), like
// the fonts: an SVG file imported from the code gets a random placeholder in the source map of the start chunk, so two
// builds would differ (`npm run build:check`, section 10.2), and inline markup would weigh on the initial JavaScript.
export function DfxLogo({ label }: { readonly label: string }) {
  return <span role="img" aria-label={label} className="dw-logo" data-testid="shell.logo" />;
}
