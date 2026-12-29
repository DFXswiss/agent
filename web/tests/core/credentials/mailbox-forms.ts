// What a stored subscription of either kind may hold beside the contract of its body: an own mailbox in every form of
// `contracts/credentials/mailbox.json` (the agent tool stored such ones) and the fields of a later version. A client
// reads both and writes neither (`readableBody`).
import { body, PASSWORD, providerBody, WG } from './mail-hub';

/** Each form of an own mailbox the contract of a subscription does not name, with what it holds more; `signsIn`: it has
 *  the password a device needs to log the subscription in with it (`mailboxSignsIn`). */
export const MAILBOX_FORMS = [
  { form: 'a name', mailbox: body({ name: 'sign-in' }), signsIn: true },
  { form: 'a purpose', mailbox: body({ purpose: 'sign-in mails' }), signsIn: true },
  { form: 'a release', mailbox: body({ use: { wgs: [WG] } }), signsIn: true },
  {
    form: 'an SMTP server',
    mailbox: body({ smtp_host: 'smtp.example.com', smtp_port: 465, smtp_saves_sent: true }),
    signsIn: true,
  },
  { form: "the provider's sign-in", mailbox: providerBody({ name: 'sign-in' }), signsIn: false },
];
export const FORMS_ADDRESS = body().email;
/** No page may show one of these. */
export const FORMS_SECRETS = new RegExp(`${PASSWORD}|OAUTHCANARY`);

/** A field a later version added, at each place of a body; `alone`: the own mailbox alone holds it, so its removal is
 *  written and every other change is refused with that advice (`wholeRefusal`). */
export const LATER_FIELDS = [
  { place: 'the body', extra: { later: 1 }, alone: false },
  { place: 'its use', extra: { use: { pool: false, orgs: [], later: 1 } }, alone: false },
  { place: 'its mailbox', extra: { mailbox: body({ later: 1 }) }, alone: true },
  { place: "its mailbox's release", extra: { mailbox: body({ use: { wgs: [WG], later: 1 } }) }, alone: true },
];
