# RFC — `manilov-network` boot reliability (health race, dead-man, stable binary path)

**Status:** proposed (2026-11-28); image-side implementation landed locally
2026-11-28 — see [`docs/plans/manilov-network-boot-reliability.md`](../plans/manilov-network-boot-reliability.md)
and [ADR 0012](../adr/0012-manilov-container-sshd-and-boot-ordering.md). The
RFC's "preferred" blocking sshd retry was replaced by a soft apply-time check
because the unit is ordered before `network.target` (see ADR 0012 D2).
Deployment on `@terra` is still operator-gated. **Implementer:** the
`Unix_dotfiles` harness (this file is a handoff; do not implement from the
bootstrap session).
**Scope:** image side of `@NikolaiGogol` / `services.manilov-network`.
**Companion (bootstrap, not this RFC):** `host-relinquish` must release the
uplink address after `networkctl reload`; a host-side watcher must restore the
`.network` drop-in when the applier records `rolled-back`. See the bootstrap
incident doc
`docs/investigations/MANILOV-MVP-001__incident-2026.11.28-lockout-and-recovery.md`.

## 1. Context

The `bridge` profile applied successfully on `@terra` when invoked manually
after the container was fully booted (`phase=unconfirmed`, `br0` on
`192.168.100.19`, both `manilov_vm` tables at `hook forward priority -10`). The
same apply failed at container boot, and the safety mechanisms did not hold.
Three image-side defects were observed; one more is a tooling contract gap.

Image: `ds-omega/nikolai-gogol:f5a8a22d97f4`.

## 2. Defects and evidence

### D1 — health probe races `sshd` at boot

- `manilov-network.service` is `wantedBy=multi-user.target`,
  `after=["network-pre.target"]`, `before=["network.target"]`, `ExecStart=…
  apply` (`modules/nixos/services/manilov-network/default.nix:100-114`).
- `probe_health` for `bridge` checks `sshd_listening`, which greps `ss -ltn`
  for port 22 (`packages/manilov-network/manilov-network.sh:864-868`, `:820-869`).
- At boot the unit ran ~1 s after the container started, before sshd listened:
  journal `manilov-network: bridge health probe failed; rolling back
  immediately`; state `phase=rolled-back`, `handoff.reason="health"`,
  `appliedAt=12:00:35`, container started `12:00:34`.
- A manual `systemctl restart manilov-network.service` after boot reached
  `unconfirmed` with `sshd=pass`.

### D2 — the dead-man is recorded but not alive

- `state.json` had `deadmanArmed:true`,
  `deadmanUnit:"manilov-network-deadman-nikolaigogol"`,
  `confirmDeadline:300`, `appliedAt:12:40:36Z`; the window expired at 12:45:36
  with **no rollback**.
- `systemctl list-units 'manilov-network-deadman*'` was **empty**.
- `arm_and_record_deadman` attempts a transient `systemd-run` unit inside the
  container and records the unit name without proving it is live
  (`manilov-network.sh:897-946`). There is no fallback when `systemd-run` fails
  or the unit exits immediately.

### D3 — unstable binary path

- The unit's `ExecStart` is a store path, e.g.
  `/nix/store/2nsw76chpy5fza4afwwzf1q8s72x66yr-manilov-network/bin/manilov-network`.
- `/run/current-system/sw/bin/manilov-network` does **not** exist, so any tool
  that assumes it (the bootstrap `host-cutover` runner did) polls `unknown`.
- `status --json` itself is fine; the problem is the path contract.

### D4 (decision) — container sshd port

- The image enables `services.sshd` but sets no `services.openssh.ports`, so the
  container listens on **22** (host netns). The bootstrap var
  `nixos_container_ssh_port: 2223` assumes 2223. `verify` uses Docker, so this
  is not a datapath blocker, but direct SSH/`nixos_edge_sync` are mismatched.

## 3. Required changes (image)

### R1 — make the health probe tolerate boot ordering

Preferred: retry only the `sshd` check inside `probe_health` for a bounded time
(e.g. up to 30–60 s, 1 s apart) before recording `fail`. Keep `br0-*` and
`default-route` checks immediate.

Alternative (or belt-and-braces): add an `ExecStartPre` to
`systemd.services.manilov-network` that waits for `ss -ltn` to show `:22`
(bounded, then proceed so the probe still decides). Do **not** add
`after=["sshd.service"]` while the unit is `before=["network.target"]` — that
would create an ordering cycle (`sshd` is normally after `network.target`).

Acceptance: a cold container boot reaches `unconfirmed` (or `applied` for
`proxyarp`) without a manual restart; the journal no longer shows a
health rollback caused solely by `sshd`.

### R2 — guarantee the dead-man is live, or fail closed

- After `systemd-run`, verify the unit is active/loaded; record
  `deadmanArmedAt` only when the unit is confirmed live.
- If `systemd-run` is unavailable or the unit exits, fall back to a mechanism
  that survives: a persistent systemd timer/service, or a detached process whose
  PID is recorded and checked.
- `watchdog` must enforce an expired `unconfirmed` window (currently it only
  rolls back on `health=fail`, `manilov-network.sh:cmd_watchdog`).
- `status --json` should expose whether the dead-man is actually live
  (e.g. `deadmanLive`), not just `deadmanArmed`.

Acceptance: with a short `confirmDeadline`, an unconfirmed apply rolls back on
its own; `status` shows a live dead-man while armed; no state says `armed` when
no unit exists.

### R3 — provide a stable binary path

Either add the package to `environment.systemPackages` so
`/run/current-system/sw/bin/manilov-network` exists, or document that callers
must resolve `systemctl show -p ExecStart manilov-network.service`. Prefer the
stable symlink; it removes a whole class of tooling assumptions.

Acceptance: `docker exec <ctr> /run/current-system/sw/bin/manilov-network status
… --json` works after boot, and the bootstrap runner can poll without
store-path discovery.

### R4 — decide the sshd port

Either set `services.openssh.ports = [ 2223 ]` in the NikolaiGogol systems, or
change the bootstrap `nixos_container_ssh_port` to `22`. Record the decision in
the RFC/ADR; do not leave the two repos disagreeing.

## 4. Cross-repo companions (bootstrap, for the other session)

These are **not** in this RFC's code scope, but the acceptance of the whole
cutover depends on them:

- **C1:** `host-relinquish` must flush/reconfigure the uplink address after
  `networkctl reload`; reload alone leaves `192.168.100.19` on `eth1`.
- **C2:** implement the ADR 0006 D5 host watcher: when
  `/var/lib/manilov-network/state.json` has `phase=rolled-back` and
  `handoff.to=host`, remove the recorded drop-in and `networkctl reload`, so
  `eth1` re-DHCPs `.19`. Without it a rolled-back apply strands the host.
- **C3:** `host-cutover.sh` must poll via the stable path (R3) or
  `systemctl is-active`; it must not assume `/run/current-system/sw/bin/…`.

## 5. Acceptance criteria (whole cutover)

- Cold boot of the container reaches a healthy `bridge` apply without a manual
  restart.
- An unconfirmed apply auto-rolls back at the deadline and the host regains
  `.19` (C2), with no physical access needed.
- `confirm` from `.19` succeeds and `status` reports `phase=applied`,
  `health=pass`, and no live dead-man.
- The same image serves `@salt` (`proxyarp`) unchanged.
- `nft list ruleset` shows the two drop-only `manilov_vm` tables at
  `priority -10` and `MANILOV_FORWARD` jumped first in the host `FORWARD`.

## 6. Rollout

1. Implement R1–R3 (and R4 decision) in `Unix_dotfiles`.
2. Rebuild one image; keep the previous content tag for rollback.
3. Re-import on `@terra`; re-run the cutover with `eth0` cabled as a live
   rescue path.
4. Verify cold boot, dead-man rollback, and confirm; then survive a container
   restart and a host reboot.
5. Only then remove the manual Option-1 workaround
   (`/var/lib/manilov-network/manual-apply.sh`).

## 7. Open questions

- Is `systemd-run` expected to work inside the `boot.isContainer = true`
  systemd? If not, R2 must use a persistent unit from the outset.
- Should the watchdog roll back on `degraded` (e.g. `br0-link` down) or only on
  `fail`? Today it is `fail` only; that is why a carrier-down bridge stayed
  `unconfirmed` indefinitely.
- Does `sshd_listening` need to check the container's sshd specifically, or is
  any `:22` listener acceptable (host netns shares sockets)?

## 8. Image-side resolution (2026-11-28)

- **R1:** `probe_health` is mode-aware. `apply` runs the sshd check `soft`
  (not listening ⇒ `degraded`); `watchdog`/`confirm` run it `strict`. A
  blocking retry was rejected as ordering-dependent: the unit is
  `Before=network.target`, `sshd.socket` has no ordering edge against it, and
  the per-connection `sshd@.service` is `After=network.target`. A retry would
  either delay `network.target` or deadlock until timeout. See ADR 0012 D2.
- **R2:** the transient dead-man receives the marker environment via
  `systemd-run --setenv=`, is verified live before `deadmanArmedAt` is
  written, and falls back to a verified detached process. `status --json`
  gains `deadmanLive`; the watchdog enforces the `unconfirmed` deadline and
  re-arms a missing dead-man.
- **R3:** `cfg.package` is added to `environment.systemPackages`, providing
  `/run/current-system/sw/bin/manilov-network`.
- **R4:** both `NikolaiGogol` systems set `services.openssh.ports = [ 2223 ]`;
  the probe reads `MANILOV_SSHD_PORT` (default 2223).
- **Companions C1–C3** remain bootstrap-repo work and were not touched here.
