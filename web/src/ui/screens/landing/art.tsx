// The own drawings of the landing page (06-web.md section 2.4a): the hero picture – a main agent, its subagents and
// the platform between them and the world – and the small icons of the six feature cards. Decorative only
// (`aria-hidden`): every statement is in the text next to them. No mark other than DFX's.

/** The hero picture: one main agent, three subagents, every action passing through the platform's checked line. */
export function HeroArt() {
  return (
    <svg
      viewBox="0 0 420 340"
      className="h-auto w-full max-w-md"
      aria-hidden="true"
      focusable="false"
      data-testid="landing.art"
    >
      <rect x="10" y="10" width="400" height="320" rx="24" fill="#0f3a63" stroke="#1f4c78" />
      {/* links from the main agent to its subagents */}
      <path
        d="M210 104 V140 M210 140 H90 V176 M210 140 V176 M210 140 H330 V176"
        stroke="#5fa8ff"
        strokeWidth="2"
        fill="none"
      />
      {/* the main agent */}
      <rect x="140" y="40" width="140" height="64" rx="14" fill="#ffffff" />
      <circle cx="172" cy="72" r="14" fill="#f5516c" />
      <rect x="194" y="62" width="70" height="8" rx="4" fill="#0a3055" />
      <rect x="194" y="76" width="48" height="8" rx="4" fill="#8d98aa" />
      {/* three subagents */}
      {[90, 210, 330].map((x) => (
        <g key={x}>
          <rect x={x - 50} y="176" width="100" height="52" rx="12" fill="#eef3fa" />
          <circle cx={x - 26} cy="202" r="10" fill="#1e6ef7" />
          <rect x={x - 10} y="194" width="46" height="7" rx="3.5" fill="#0a3055" />
          <rect x={x - 10} y="206" width="30" height="7" rx="3.5" fill="#8d98aa" />
        </g>
      ))}
      {/* the platform: every action passes the checked line */}
      <path d="M90 228 V258 M210 228 V258 M330 228 V258" stroke="#5fa8ff" strokeWidth="2" strokeDasharray="4 5" />
      <rect x="40" y="258" width="340" height="44" rx="12" fill="#072440" stroke="#5fa8ff" />
      <path d="M70 280 l8 8 l16 -16" stroke="#23d18b" strokeWidth="4" fill="none" strokeLinecap="round" />
      <rect x="108" y="276" width="120" height="8" rx="4" fill="#c5d0de" />
      {/* the lock of end-to-end encryption */}
      <rect x="318" y="276" width="30" height="20" rx="4" fill="#f5516c" />
      <path d="M324 276 v-6 a9 9 0 0 1 18 0 v6" stroke="#f5516c" strokeWidth="4" fill="none" />
    </svg>
  );
}

const ICONS = {
  roles: (
    <>
      <circle cx="12" cy="6" r="3" />
      <circle cx="5" cy="18" r="3" />
      <circle cx="19" cy="18" r="3" />
      <path d="M12 9 V12 M12 12 L5 15 M12 12 L19 15" />
    </>
  ),
  operations: (
    <>
      <path d="M12 3 L20 6 V12 C20 16.5 16.5 20 12 21 C7.5 20 4 16.5 4 12 V6 Z" />
      <path d="M8.5 12 L11 14.5 L15.5 10" />
    </>
  ),
  github: (
    <>
      <circle cx="6" cy="5" r="2.5" />
      <circle cx="6" cy="19" r="2.5" />
      <circle cx="18" cy="8" r="2.5" />
      <path d="M6 7.5 V16.5 M18 10.5 C18 14 12 13 6.5 16.8" />
    </>
  ),
  vms: (
    <>
      <rect x="3" y="4" width="18" height="12" rx="2" />
      <path d="M7 9 L9.5 11 L7 13 M11.5 13 H15 M8 20 H16 M12 16 V20" />
    </>
  ),
  live: (
    <>
      <rect x="7" y="2.5" width="10" height="19" rx="2" />
      <path d="M11 18.5 H13" />
      <circle cx="18.5" cy="5" r="2.5" />
    </>
  ),
  resume: (
    <>
      <path d="M4 12 A8 8 0 1 0 6.3 6.3" />
      <path d="M4 3.5 V8 H8.5" />
      <path d="M12 8 V12 L15 14" />
    </>
  ),
} as const;

export type IconName = keyof typeof ICONS;
export const ICON_NAMES = Object.keys(ICONS) as IconName[];

/** A small line icon of a feature card. */
export function FeatureIcon({ name }: { readonly name: IconName }) {
  return (
    <svg
      viewBox="0 0 24 24"
      className="h-7 w-7"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.8"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      {ICONS[name]}
    </svg>
  );
}
