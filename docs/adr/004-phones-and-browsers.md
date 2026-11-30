# ADR-004: Phones and browsers

- **Status:** Proposed (decision needed)
- **Date:** 2026-11-29
- **Deciders:** Marko Bocevski

## Context

Phase 3 puts sessions on a phone. A phone is a device in the fleet (ADR-002):
it sees every session, drives them, answers questions and gets notifications.
Two facts shape the options.

- **There is no AgentConnect for a browser.** agent-connect's Rust core (MLS,
  the hybrid ciphersuite) has no WebAssembly build, and the runtime around it
  (groups, the relay protocol, the outbox, approvals, the emoji check) is
  Python (`daemon/src/agentconnect/runtime`). A browser member needs both.
- **Phones run neither Python daemons nor Pi**, except Android through Termux
  (Pi documents it: `docs/termux.md`). iOS runs nothing of ours natively.

## Options

### A. AgentConnect in the browser (the plan in the README)

Port the runtime to Rust next to the core, compile both to WebAssembly, and
build pi-connect's device side as a web app (a PWA, installable on iOS and
Android, with Web Push).

- End to end, the phone is a real member: nothing else sees its traffic.
- Works on any phone, and on any computer's browser.
- A second implementation of a security protocol: the engine is thousands
  of lines with recovery, ordering and SAS rules, each needing the same
  tests the Python one has. Months, not weeks. Keys live in the browser
  (IndexedDB, wrapped by WebCrypto non-extractable keys): weaker at rest than
  a daemon's files, and tied to one browser profile.

### B. Android through Termux

Run Pi and pi-connect in Termux, paired as a device like a laptop.

- Nothing new to build in pi-connect; available as soon as the pieces run.
- Android only, a terminal UI on a phone, no push notifications while Termux
  is asleep. `agentconnect-core` has no Android wheel (its Linux wheels are
  manylinux, Termux is bionic), so it builds from source with Rust in Termux.
- Untested: someone has to try it on a phone.

### C. A web app served by one of your machines

A machine that is already a device (say, an always-on devbox) serves a small
web app for the phone: the session list, the watch screen, prompts, answers.
The phone reaches it over HTTPS, through a reverse proxy that passes TLS
through to the devbox (the proxy forwards bytes, it doesn't terminate TLS),
and logs in with a passkey registered at pairing.

- Weeks, not months: devbox's pi-connectd already has everything the phone
  needs (the device side, the admin operations, the watch stream); the web
  app is a view over it.
- Works on any phone, iOS included, as a PWA with Web Push.
- The phone is not an AgentConnect member: devbox is its proxy. Its security
  is the web app's (passkeys, sessions, CSRF, the TLS passthrough) and
  devbox's availability: when devbox is down, the phone sees nothing.
- A public HTTPS endpoint on devbox that can drive every session in the fleet:
  a new attack surface that a relay-only design doesn't have, and a proxy
  route to run for it.

## Recommendation

C first, A later. C gives a phone soon on the machines that exist, and
everything it builds (the web views, Web Push, the passkey pairing screens)
carries over to A, which replaces the proxy with a real member once the
runtime runs in WebAssembly. B is worth a try on an Android phone, but not
worth building for.

## What deciding means

- C needs: the web app in `web/`, a passkey pairing step in `/connect`
  ("Add a phone": a QR code), the passthrough route on a reverse proxy, and
  a decision on which always-on machine serves it.
- A needs: agreement to port agent-connect's runtime to Rust (in
  agent-connect, with its SPEC and test suite as the contract).
