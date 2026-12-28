// A platform device behind the fake hub for the login dialogs in jsdom: it announces its features
// (`GET /v1/me/devices`), keeps every login the page sends (`POST /v1/device-requests`) and answers it with
// sealed responses the test gives (`respond`); `opened` reads a sent request as the device would. `verify` is a check
// for humans as the runner sends it: the picture sealed like a response (`seq` = its frame, not final) into the hub's
// relay - the view's `picture`, never a stored response - and then the response `verify {frame}` (ADR-100 amendment
// of 2026-12-12: the hub stores no pictures).
import { act } from '@testing-library/react';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { bodyJson } from '../../src/core/encoding/json';
import { openRequest, sealResponse } from '../../src/core/crypto/request';
import type { HubError } from '../../src/core/net/signedFetch';
import { noteResponse } from '../../src/core/store/slices/requests';
import type { CredWorld } from '../core/credentials/world';

export const PARALLEL = ['subscriptions', 'subscriptions.addresses', 'subscriptions.parallel'];
/** A device that runs the logins of both agent programs side by side. */
export const BOTH = [...PARALLEL, 'login.program', 'login.program_options'];

export interface Sent {
  id: string;
  posted: { envelope: never; slot?: string };
  bodies: { body: unknown; final: boolean }[];
  tick: number;
  /** The relayed picture (`{frame, body}`: the frame of its header and the sealed plaintext), null without one. */
  picture: { frame: number; body: unknown } | null;
}

export function device(t: CredWorld) {
  const sent: Sent[] = [];
  let refuse: HubError | null = null;
  t.client.on('POST /v1/device-requests', (posted) => {
    if (refuse !== null) throw refuse;
    const header = (posted as { envelope: { header: { id: string; kind: string } } }).envelope.header;
    const request: Sent = { id: header.id, posted: posted as Sent['posted'], bodies: [], tick: 0, picture: null };
    sent.push(request);
    const seal = (id: string, seq: number, final: boolean, body: unknown) =>
      sealResponse(
        {
          v: 1,
          id,
          user: t.me.id,
          device: t.device.id,
          kind: header.kind,
          in_reply_to: request.id,
          seq,
          final,
          ts: '2026-11-21T12:00:01.000Z',
          enc_alg: 'HPKE-X25519-A256GCM',
        },
        t.me.identity.kemPublic(),
        bodyJson(body),
        t.device.identity.sig.privateKey,
      );
    t.client.on(`GET /v1/device-requests/${header.id}`, async () => {
      const responses = [];
      const prefix = `0190f000-0000-7000-8000-0000000${String(sent.indexOf(request)).padStart(2, '0')}`;
      for (const [index, item] of request.bodies.entries()) {
        const envelope = await seal(`${prefix}${index}f0`, index + 1, item.final, item.body);
        responses.push({ seq: index + 1, envelope, created_at: '2026-11-21T12:00:01.000Z' });
      }
      const { picture } = request;
      return {
        request_id: request.id,
        kind: header.kind,
        device_id: t.device.id,
        state: 'delivered',
        created_at: '2026-11-21T12:00:00.000Z',
        expires_at: '2026-11-21T12:15:00.000Z',
        responses,
        picture:
          picture === null
            ? null
            : { frame: picture.frame, envelope: await seal(`${prefix}9fe`, picture.frame, false, picture.body) },
      };
    });
    return { request_id: header.id, state: 'pending' };
  });
  const respond = async (index: number, answer: unknown, final = false) => {
    const request = sent[index]!;
    request.bodies.push({ body: answer, final });
    request.tick += 1;
    await act(async () => noteResponse(t.store, request.id, request.tick));
  };
  /** A check for humans: the picture into the relay (`image` null: none), then the response `verify {frame}`. */
  const verify = async (index: number, frame: number, image: unknown) => {
    sent[index]!.picture = image === null ? null : { frame, body: { frame, image } };
    await respond(index, { step: 'verify', frame });
  };
  const opened = async (index: number) => {
    const envelope = sent[index]!.posted.envelope;
    const plain = await openRequest(t.device.identity.kem, envelope, b64uDecode(t.me.identity.public().sig));
    return JSON.parse(fromUtf8(plain)) as Record<string, unknown>;
  };
  return { sent, respond, verify, opened, refuse: (error: HubError | null) => (refuse = error) };
}

export function features(t: CredWorld, announced: string[]) {
  t.client.on('GET /v1/me/devices', () => ({
    devices: [
      {
        device_id: t.device.id,
        kind: 'platform',
        org_id: t.org,
        wg_ids: [t.wg],
        online: true,
        last_seen_at: null,
        features: announced,
      },
    ],
  }));
}
