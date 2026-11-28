# ADR 0012: Manilov container sshd port, boot-safe health, and dead-man liveness

- Status: Accepted (image side), 2026-11-28. Deployment/verification on
  `@terra` remains an operator-gated step.
- Related: [RFC — manilov-network boot reliability](../rfc/RFC-manilov-network-boot-reliability.md),
  [ADR 0010](0010-manilov-network-ownership.md),
  [ADR 0011](0011-container-datapath-ownership.md)
- Scope: `Unix_dotfiles` image side: the `services.manilov-network` module,
  the `manilov-network` applier, and the two `NikolaiGogol` container systems.
  It does not change the host-side relinquish, watcher, or cutover runner.

## Context

The RFC records four image-side defects observed on `@terra` on 2026-11-28:
the boot-time health probe raced sshd, the dead-man was recorded but not
alive, the applier binary had no stable path, and the container sshd port
disagreed with the bootstrap. Two constraints were not visible in the RFC text
and drive these decisions:

1. `systemd.services.manilov-network` runs `Before=network.target`, while
   NixOS sshd is socket-activated in this nixpkgs revision: `sshd.socket`
   (wanted by `sockets.target`, with no ordering edge against
   `network.target`) accepts connections, and the per-connection
   `sshd@.service` is `After=network.target`. An in-unit wait for the listener
   is therefore ordering-dependent: it can delay `network.target`, and a wait
   that depends on the per-connection service can deadlock until timeout.
2. The container shares the host network namespace, so a `:22` listener is
   ambiguous and can collide with host services.

## Decisions

### D1 — Container sshd listens on 2223

`services.openssh.ports = [ 2223 ]` in both
`systems/x86_64-docker/NikolaiGogol/default.nix` and
`systems/x86_64-linux/NikolaiGogol_inner/default.nix`. The module exposes
`services.manilov-network.sshdPort` (default `2223`) and passes it to the
applier as `MANILOV_SSHD_PORT`, so the health probe and the image agree.

Consequences: the bootstrap `nixos_container_ssh_port` stays `2223`; the host
firewall/`INPUT_PROTECT` must permit 2223 from the management subnet. Direct
SSH and `nixos_edge_sync` now match the image instead of silently targeting a
port the image never opened.

Rejected: keep 22 and change the bootstrap to 22. The container shares the
host netns; 22 is both ambiguous for the probe and a likely collision with the
host sshd. The bootstrap already assumes 2223.

### D2 — The apply-time sshd check is soft; no blocking wait

The `sshd` health check has two modes:

- `soft` (used by `apply`): not listening ⇒ `degraded`, never `fail`.
- `strict` (used by `watchdog` and `confirm`): not listening ⇒ `fail`.

The datapath checks (`br0-link`, `br0-address`, `default-route`, or the
proxyarp tap checks) stay immediate and hard.

Rationale: the applier has no ordering edge to `sshd.socket` and is ordered
before `network.target`, so the port may legitimately not be open yet when
`apply` runs. A bounded retry would either hold `network.target` open until the
socket starts or deadlock until timeout if it depends on `sshd@.service`; both
delay boot without guaranteeing success. Softening the check at apply time
removes the ordering dependency; strict checks after boot retain the safety
signal. `confirm` re-probes, so a datapath that has since become healthy is
confirmed on current state rather than a stale apply-time verdict.

Rejected: remove `Before=network.target`. It would permit a real retry but
changes the ordering guarantee for every service that expects the datapath
before `network.target`, and invalidates the module contract check. Not
required for the acceptance criteria.

### D3 — A recorded dead-man must be a live dead-man

- `arm_deadman` passes the marker environment to the transient unit with
  `systemd-run --setenv=…` (the manager environment does not contain
  `MANILOV_IMAGE_ID`/`MANILOV_ALLOWED_SELECTORS`), then proves the unit is
  active before returning.
- `arm_and_record_deadman` records `deadmanArmedAt` only after that proof.
- If the transient unit is not live, the applier falls back to a detached
  `setsid` process whose PID is verified with `kill -0`; if both fail, arming
  fails closed and no "armed" state is written.
- `status --json` exposes `deadmanLive` in addition to `deadmanArmed`.
- The watchdog enforces expiry for `unconfirmed` and re-arms a missing
  dead-man for the remaining window; if it cannot re-arm, it rolls back.
- A matching `apply` no-op in `unconfirmed` re-arms or rolls back instead of
  returning with no enforcement (the container-restart case).

### D4 — Stable binary path

The module adds `cfg.package` to `environment.systemPackages`, so
`/run/current-system/sw/bin/manilov-network` exists after boot. Callers no
longer need to parse `systemctl show -p ExecStart`.

## Acceptance

- Cold boot reaches `unconfirmed` (bridge) or `applied` (proxyarp) without a
  manual restart; the journal contains no health rollback caused solely by
  sshd.
- With a short `confirmDeadline`, an unconfirmed apply rolls back on its own.
- `status --json` reports `deadmanLive` and never claims a live dead-man when
  no timer/process exists.
- `/run/current-system/sw/bin/manilov-network status --json` works in the
  container after boot.
- `services.openssh.ports == [ 2223 ]` in both systems.

## Out of scope

The host-side flush (C1), the host rollback watcher (C2), and the
`host-cutover` poll path (C3) remain bootstrap-repo work. Deployment and the
`@terra` cold-boot/restart/reboot drill are operator-gated.
