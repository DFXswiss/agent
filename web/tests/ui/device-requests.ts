// A platform device behind the fake hub for the login dialogs in jsdom: it announces its features
// (`GET /v1/me/devices`), keeps every `claude.login` the page sends (`POST /v1/device-requests`) and answers it with
// sealed responses the test gives (`respond`); `opened` reads a sent request as the device would.
import { act } from '@testing-library/react';
import { b64uDecode } from '../../src/core/encoding/b64u';
import { fromUtf8 } from '../../src/core/encoding/bytes';
import { bodyJson } from '../../src/core/encoding/json';
import { openRequest, sealResponse } from '../../src/core/crypto/request';
import type { HubError } from '../../src/core/net/signedFetch';
import { noteResponse } from '../../src/core/store/slices/requests';
import type { CredWorld } from '../core/credentials/world';

export const PARALLEL = ['subscriptions', 'subscriptions.parallel'];

export interface Sent {
  id: string;
  posted: { envelope: never; slot?: string };
  bodies: { body: unknown; final: boolean }[];
  tick: number;
}

export function device(t: CredWorld) {
  const sent: Sent[] = [];
  let refuse: HubError | null = null;
  t.client.on('POST /v1/device-requests', (posted) => {
    if (refuse !== null) throw refuse;
    const header = (posted as { envelope: { header: { id: string; kind: string } } }).envelope.header;
    const request: Sent = { id: header.id, posted: posted as Sent['posted'], bodies: [], tick: 0 };
    sent.push(request);
    t.client.on(`GET /v1/device-requests/${header.id}`, async () => {
      const responses = [];
      for (const [index, item] of request.bodies.entries()) {
        const response = {
          v: 1,
          id: `0190f000-0000-7000-8000-0000000${String(sent.indexOf(request)).padStart(2, '0')}${index}f0`,
          user: t.me.id,
          device: t.device.id,
          kind: header.kind,
          in_reply_to: request.id,
          seq: index + 1,
          final: item.final,
          ts: '2026-11-21T12:00:01.000Z',
          enc_alg: 'HPKE-X25519-A256GCM',
        };
        const envelope = await sealResponse(
          response,
          t.me.identity.kemPublic(),
          bodyJson(item.body),
          t.device.identity.sig.privateKey,
        );
        responses.push({ seq: index + 1, envelope, created_at: response.ts });
      }
      return {
        request_id: request.id,
        kind: header.kind,
        device_id: t.device.id,
        state: 'delivered',
        created_at: '2026-11-21T12:00:00.000Z',
        expires_at: '2026-11-21T12:15:00.000Z',
        responses,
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
  const opened = async (index: number) => {
    const envelope = sent[index]!.posted.envelope;
    const plain = await openRequest(t.device.identity.kem, envelope, b64uDecode(t.me.identity.public().sig));
    return JSON.parse(fromUtf8(plain)) as Record<string, unknown>;
  };
  return { sent, respond, opened, refuse: (error: HubError | null) => (refuse = error) };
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
