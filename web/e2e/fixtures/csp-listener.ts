// Records every `securitypolicyviolation` of every page of a context (06-web.md section 10.2), for the fixtures of the
// suite (`test.ts`) and of a run against a running system (`environment-guard.ts`).
import type { BrowserContext } from '@playwright/test';

export interface CspViolation {
  readonly page: string;
  readonly directive: string;
  readonly blocked: string;
  readonly sample: string;
}

export const CSP_BINDING = '__agentCspViolation';

const listener = `document.addEventListener('securitypolicyviolation', (e) => {
  window['${CSP_BINDING}']({ page: location.href, directive: e.effectiveDirective, blocked: e.blockedURI, sample: e.sample });
});`;

export async function listenForCspViolations(context: BrowserContext, violations: CspViolation[]): Promise<void> {
  await context.exposeBinding(CSP_BINDING, (_source, violation: CspViolation) => {
    violations.push(violation);
  });
  await context.addInitScript({ content: listener });
}
