"""MTProto double (ADR-904 stage S2b): a Telegram data center for the Telethon 1.46.0 client, on loopback; standard
library only (AES-256-IGE, RSA and the TL serialisation are written here).

- `double`: `MtprotoDouble`, its state and fault hooks; the entry point of the tests.
- `connection`: the TCP "full" transport, auth key creation and encrypted messages (on `agent_doubles.mail.tcp`).
- `api`: accounts, peers, messages, auth keys and the API methods served on them.
- `tl`: the TL schema subset of layer 233 and its serialisation; `crypto`: AES-256-IGE, RSA, DH and SRP.
"""
