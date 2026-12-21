// U-WEB-work-navigation (WM-18): which failure of `POST /v1/tasks` may have created its task - its answer was lost, so
// the capture form keeps the request and never sends a new task unasked - and which one is a refusal of the hub that
// created nothing (`answerInDoubt` of `core/tasks/send.ts`).
import { describe, expect, it } from 'vitest';
import { CryptoError } from '../../../src/core/crypto/errors';
import { HubError } from '../../../src/core/net/signedFetch';
import { answerInDoubt, SendError } from '../../../src/core/tasks/send';

describe('a failed capture request', () => {
  it.each([
    ['no answer at all (a broken connection, status 0)', new HubError('unavailable', 0), true],
    ['a 200 whose body does not fit', new HubError('unavailable', 200), true],
    ['a 2xx whose signature does not verify', new HubError('signature_invalid', 201), true],
    ['a 2xx answered at a skewed time', new HubError('time_skew', 200), true],
    ['401 time_skew (the hub refused the request time)', new HubError('time_skew', 401), false],
    ['an unsigned 400 of a proxy', new HubError('request_invalid', 400), false],
    ['a 4xx whose signature does not verify', new HubError('signature_invalid', 403), true],
    ['400 request_invalid', new HubError('request_invalid', 400), false],
    ['403 forbidden', new HubError('forbidden', 403), false],
    ['404 not_found', new HubError('not_found', 404), false],
    ['409 conflict (another rule of the hub)', new HubError('conflict', 409), false],
    ['409 id_conflict (the hub holds a task under this ID)', new HubError('id_conflict', 409), true],
    ['413 too_large', new HubError('too_large', 413), false],
    ['429 rate_limited (nothing created; the retry keeps the ID)', new HubError('rate_limited', 429), false],
    ['500 internal', new HubError('internal', 500), true],
    ['503 unavailable', new HubError('unavailable', 503), true],
    ['a failure that is no HubError', new TypeError('failed to read'), true],
  ])('after the request went out: %s is in doubt: %s', (_name, failure, doubt) => {
    expect(answerInDoubt(failure, true)).toBe(doubt);
  });

  it.each([
    ['the device step of a start failed (503)', new HubError('unavailable', 503)],
    ['the preparation failed', new SendError('log_empty')],
    ['the sealing failed', new CryptoError('header_invalid')],
    ['no answer of the device step', new HubError('unavailable', 0)],
  ])('before the request went out: %s created nothing', (_name, failure) => {
    expect(answerInDoubt(failure, false)).toBe(false);
  });
});
