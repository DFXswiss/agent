import { useEffect, useRef } from 'react';
import { useI18n } from '../i18n';

const REDUCED_MOTION = '(prefers-reduced-motion: reduce)';

/** DFX loader shown until the first application page replaces it. */
export function BootLoader() {
  const { t } = useI18n();
  const svg = useRef<SVGSVGElement>(null);

  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return;
    if (!window.matchMedia(REDUCED_MOTION).matches) return;
    const animation = svg.current as SVGSVGElement;
    animation.pauseAnimations();
    animation.setCurrentTime(0);
  }, []);

  return (
    <div
      role="status"
      aria-label={t('shell.loading')}
      data-testid="boot.loader"
      className="flex min-h-screen items-center justify-center bg-gray-50"
    >
      <svg
        ref={svg}
        xmlns="http://www.w3.org/2000/svg"
        width="136"
        // the height of the view box at that width (an SVG length: "auto" is none, and the browser logs an error)
        height="44"
        viewBox="-4 -4 552 178"
        fill="none"
        aria-hidden="true"
      >
        <path
          d="M61.5031 0H124.245C170.646 0 208.267 36.5427 208.267 84.0393C208.267 131.536 169.767 170.018 122.288 170.018H61.5031V135.504H114.046C141.825 135.504 164.541 112.789 164.541 85.009C164.541 57.2293 141.825 34.5136 114.046 34.5136H61.5031V0ZM266.25 31.5686V76.4973H338.294V108.066H266.25V170H226.906V0H355.389V31.5686H266.25ZM495.76 170L454.71 110.975L414.396 170H369.216L432.12 83.5365L372.395 0H417.072L456.183 55.1283L494.557 0H537.061L477.803 82.082L541.191 170H495.778H495.76Z"
          fill="none"
          className="stroke-theme-loader"
          strokeWidth="4"
          strokeLinejoin="round"
        />
        <circle cx="120" cy="84.5" r="36" fill="none" stroke="#F5516C" strokeWidth="4">
          <animate
            attributeName="cx"
            dur="2.4s"
            repeatCount="indefinite"
            calcMode="spline"
            keyTimes="0;0.25;0.5;0.75;1"
            values="120;90;60;90;120"
            keySplines="0.12 0 0.39 0;0.61 1 0.88 1;0.12 0 0.39 0;0.61 1 0.88 1"
          />
          <animate
            attributeName="r"
            dur="2.4s"
            repeatCount="indefinite"
            calcMode="spline"
            keyTimes="0;0.25;0.5;0.75;1"
            values="36;38.88;36;33.12;36"
            keySplines="0.61 1 0.88 1;0.12 0 0.39 0;0.61 1 0.88 1;0.12 0 0.39 0"
          />
        </circle>
        <circle cx="60" cy="84.5" r="33" fill="none" stroke="#F5516C" strokeWidth="4">
          <animate
            attributeName="cx"
            dur="2.4s"
            repeatCount="indefinite"
            calcMode="spline"
            keyTimes="0;0.25;0.5;0.75;1"
            values="60;90;120;90;60"
            keySplines="0.12 0 0.39 0;0.61 1 0.88 1;0.12 0 0.39 0;0.61 1 0.88 1"
          />
          <animate
            attributeName="r"
            dur="2.4s"
            repeatCount="indefinite"
            calcMode="spline"
            keyTimes="0;0.25;0.5;0.75;1"
            values="33;30.36;33;35.64;33"
            keySplines="0.61 1 0.88 1;0.12 0 0.39 0;0.61 1 0.88 1;0.12 0 0.39 0"
          />
        </circle>
      </svg>
    </div>
  );
}
