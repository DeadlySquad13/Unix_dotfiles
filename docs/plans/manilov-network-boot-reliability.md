# Plan — `manilov-network` boot reliability (image side)

**Task:** `MANILOV-MVP-001` / `MANILOV-MVP-001-BOOTREL`
**Source RFC:** [`docs/rfc/RFC-manilov-network-boot-reliability.md`](../rfc/RFC-manilov-network-boot-reliability.md)
**Status:** implemented / verified locally. Not deployed. 2026-11-28.
Builder self-run and independent verifier PASS; result manifest:
[`manilov-network-boot-reliability.result.md`](./manilov-network-boot-reliability.result.md).
`@terra` cold-boot/restart/reboot verification remains operator-gated.
**Scope:** `Unix_dotfiles` only — module, applier, fixtures, checks, docs.
The bootstrap-side companions C1–C3 and the port value used by the bootstrap
`nixos_container_ssh_port` are out of scope.

This document is the handoff for the worker session and the durable record of
the decisions made while implementing R1–R4.

## 0. Where the work lives

| Concern | File |
| --- | --- |
| systemd units, module options, stable package path | `modules/nixos/services/manilov-network/default.nix` |
| applier CLI (health, dead-man, watchdog, status) | `packages/manilov-network/manilov-network.sh` |
| container systems (sshd port) | `systems/x86_64-docker/NikolaiGogol/default.nix`, `systems/x86_64-linux/NikolaiGogol_inner/default.nix` |
| status contract | `modules/nixos/services/manilov-network/schema/status.schema.json` |
| contract / parity checks | `checks/manilov-network-contract/default.nix`, `checks/manilov-network-parity/default.nix` |
| pure applier check + fake tools | `checks/manilov-network-pure/default.nix`, `tests/fixtures/manilov/**` |
| decision record | `docs/adr/0012-manilov-container-sshd-and-boot-ordering.md` |

## 1. Findings that constrain the implementation

These were discovered while reading the current tree. They override the RFC's
literal "preferred" wording where noted.

### F1 — a blocking sshd wait inside `apply` is ordering-dependent

`systemd.services.manilov-network` is `After=network-pre.target` and
`Before=network.target` (`default.nix:105`). In this nixpkgs revision sshd is
socket-activated: `sshd.socket` (wanted by `sockets.target`, with no ordering
edge against `network.target`) accepts connections, while the per-connection
`sshd@.service` is `After=network.target`. The applier therefore has no
ordering edge to the listener: it may run before `sshd.socket` starts, and it
is ordered before the target that starts `sshd@.service`. A retry loop inside
`apply` that waits up to 30–60 s for the port either delays `network.target`
(waiting on the socket) or deadlocks until timeout (waiting on the service).
Neither is acceptable at boot. This is the same cycle the RFC warns about for
`after=["sshd.socket"]`, reached through a different door.

**Decision:** keep the unit ordering (it is a documented invariant and a
contract check); make the sshd check *soft* at apply time and *strict* after
boot (watchdog/confirm). The datapath checks (`br0-*`, `default-route`) remain
immediate and hard. This satisfies R1's acceptance ("cold boot reaches
`unconfirmed`; no health rollback caused solely by sshd") without a boot stall.
See ADR 0012.

### F2 — the transient dead-man likely exits because it inherits no marker env

`arm_deadman` creates the transient unit with `systemd-run` but passes no
environment. A transient unit inherits the **manager** environment, not the
service's `Environment=` (the `MANILOV_IMAGE_ID` / `MANILOV_ALLOWED_SELECTORS`
that `load_marker`/`validate_marker` require). The recorded unit can start and
exit instantly with `phase=unconfirmed` still on disk. This is consistent with
D2 ("recorded but no unit exists"). The fix is to pass the service
environment explicitly with `--setenv=` and then prove liveness.

### F3 — `apply` is a no-op while `unconfirmed`, so a restart loses the dead-man

`cmd_apply` returns success for a matching `unconfirmed` state with no
re-arm. A container restart kills any transient timer/process; on reboot the
state still says `unconfirmed` and nothing enforces the deadline. R2 must
re-arm or fail closed on this path, and the watchdog must enforce expiry even
if the dead-man never fired.

### F4 — `:22` is ambiguous in the shared network namespace

The container runs with host networking. Checking `ss -ltn` for `:22` can match
the host's own listener, and the image's sshd on 22 can collide with host
services. The decided container port is **2223**, matching the bootstrap's
`nixos_container_ssh_port: 2223`; the probe must look for 2223.

## 2. Design

### R1 — boot-safe health probe

`probe_health` gains a mode argument (default `strict`):

- `bridge` / `proxyarp` link+address+route checks: unchanged, immediate.
- `sshd` check:
  - `strict` (watchdog, confirm): not listening → `fail`.
  - `soft` (apply): not listening → `degraded` with detail
    `"sshd not listening yet (unit runs before network.target)"`.
- `apply` calls `probe_health soft`; `watchdog`/`confirm` call it strict.
- The sshd probe reads `MANILOV_SSHD_PORT` (module option, default `2223`)
  instead of hardcoding 22. The netlink fixture path keeps its boolean
  `sshd` field.

`cmd_confirm` re-runs `probe_health` before gating. Reason: apply-time soft
health may be `degraded` because sshd was not up, while by confirmation time
it is `pass`; health is live state, not a frozen apply-time verdict. A fresh
probe at confirm removes the race and the unnecessary `--force`.

Rejected: remove `Before=network.target`. It would also fix the race but
changes the datapath ordering guarantee for every consumer of `network.target`
and invalidates the contract check. Not needed for acceptance.

### R2 — a live dead-man, or fail closed

`manilov-network.sh`:

1. `deadman_is_live UNIT`:
   - `process:PID` → `kill -0 PID`.
   - systemd unit → `systemctl show -p ActiveState --value UNIT.timer` is
     `active`/`activating` (fallback: `UNIT.service`).
2. `arm_deadman`:
   - Pass the marker/applier environment to the transient unit:
     `--setenv=MANILOV_IMAGE_ID=…`, `MANILOV_ALLOWED_SELECTORS=…`,
     `MANILOV_CONFIRM_DEADLINE=…`, `MANILOV_MAX_CONFIRM_DEADLINE=…`
     (plus any future marker env) so the rollback command validates.
   - After `systemd-run`, poll `deadman_is_live` for a bounded time (≈2 s).
     Only then return the unit name; otherwise stop/reset and fall through.
   - Process fallback: `setsid` child, verify with `kill -0` before returning.
   - Failure of both → `die 9`, never record a dead-man.
3. `arm_and_record_deadman` continues to set `deadmanArmedAt` only after
   `arm_deadman` proved liveness.
4. `rearm_deadman` (new) re-arms preserving `appliedAt` and `confirmDeadline`;
   used by the `unconfirmed` no-op path and watchdog.
5. `cmd_apply` no-op for matching `unconfirmed` state: if the recorded dead-man
   is not live, re-arm for the remaining time; if the deadline already passed,
   `perform_rollback "deadman"` and exit non-zero.
6. `cmd_watchdog` for `unconfirmed`:
   - if `now >= appliedAt + confirmDeadline` → roll back immediately
     (`reason=deadman`), before/independently of the health result;
   - else if the dead-man is not live → re-arm for the remaining time; if that
     fails → roll back (fail closed).
   Continue the existing health probe/rollback-on-`fail` behaviour afterward.
7. `emit_status_json` adds `deadmanLive` (bool). `deadmanArmed` stays the
   recorded intent; `deadmanLive` is the proven fact. Non-JSON `status` prints
   it too. Update `status.schema.json` with the new field (`additionalProperties:
   false` means the schema must change or status validation would fail).

Out of scope: adding `profile`/`appliedAt`/`handoff` to status (recorded as a
separate status-contract gap in the journal).

### R3 — stable binary path

`modules/nixos/services/manilov-network/default.nix` adds the applier to the
system profile:

```nix
environment.systemPackages = [ cfg.package ];
```

so `/run/current-system/sw/bin/manilov-network` exists. Add a contract
assertion (`builtins.elem cfg.package node.config.environment.systemPackages`).
Callers may still resolve `systemctl show -p ExecStart`, but no longer have to.

### R4 — container sshd port

Set the image-side decision to **2223**:

```nix
services.openssh.ports = [ 2223 ];
```

in both `systems/x86_64-docker/NikolaiGogol/default.nix` and
`systems/x86_64-linux/NikolaiGogol_inner/default.nix`. The module gains a
read-only-ish `sshdPort` option (default `2223`) exported as
`MANILOV_SSHD_PORT` for the probe; the systems remain the owner of the actual
sshd configuration. Record in ADR 0012 that the bootstrap
`nixos_container_ssh_port` must stay 2223 and that the host firewall must
permit 2223 from the management subnet.

## 3. Test plan

### 3.1 Fake tools (`tests/fixtures/manilov/fake-bin/`)

- `ss`: listen on `${MANILOV_SSHD_PORT:-22}`.
- `systemctl`: answer `show -p ActiveState --value <unit>` with `active` by
  default; honour `MANILOV_FAKE_SYSTEMD_INACTIVE=1` to answer `inactive` so
  the fallback path can be tested. Keep logging.
- `systemd-run`: log all arguments (the pure check greps for `--setenv=`).

### 3.2 Pure check (`checks/manilov-network-pure/default.nix`)

Keep the existing cases. Add:

1. **soft sshd at apply:** a `netlink-terra-sshd-late.json` fixture with
   `"sshd": false`; `apply` exits 0, phase `unconfirmed`, `health=degraded`,
   `healthChecks` contains `sshd=degraded`. Kill the process dead-man.
2. **deadmanLive:** after a normal apply (`MANILOV_DEADMAN_BACKEND=process`),
   `status --json` has `.deadmanLive == true`; after killing the recorded PID
   it is `false`.
3. **watchdog expiry:** apply with `MANILOV_CONFIRM_DEADLINE=1`, sleep 2, run
   `watchdog`; phase becomes `rolled-back`, `handoff.reason=deadman`.
4. **watchdog re-arm:** after killing the dead-man with time remaining, run
   `watchdog`; a new live PID exists and `deadmanLive` is true.
5. **systemd dead-man env:** with `MANILOV_DEADMAN_BACKEND=systemd`, the fake
   `systemd-run` log contains `--setenv=MANILOV_IMAGE_ID=` and
   `--setenv=MANILOV_ALLOWED_SELECTORS=`; `status` reports `deadmanLive=true`.

### 3.3 Contract / parity

- `manilov-network-contract`: assert `sourcePackages` contains `cfg.package`;
  assert `cfg.sshdPort == 2223`; assert `MANILOV_SSHD_PORT` is in the service
  environment.
- `manilov-network-parity`: after evaluating both systems, also compare
  `config.services.openssh.ports` and require `[ 2223 ]` (so the two systems
  cannot drift). Keep the existing fallback behaviour.
- `manilov-network-no-host-literals`: must stay clean (2223 is not a host
  literal).

### 3.4 Commands

```sh
nix build --impure --no-link --print-out-paths \
  .#checks.x86_64-linux.manilov-network-contract \
  .#checks.x86_64-linux.manilov-network-pure \
  .#checks.x86_64-linux.manilov-network-parity \
  .#checks.x86_64-linux.manilov-network-no-host-literals

nix eval --impure --json \
  .#nixosConfigurations.NikolaiGogol_inner.config.services.openssh.ports
# expect [2223]

nix eval --impure --raw \
  .#nixosConfigurations.NikolaiGogol_inner.config.systemd.services.manilov-network.environment.MANILOV_SSHD_PORT
# expect 2223
```

`--impure` is required because the flake already needs `builtins.currentSystem`
(`flake.nix:225`); this is pre-existing and unrelated.

## 4. Documentation

- ADR `docs/adr/0012-manilov-container-sshd-and-boot-ordering.md` records:
  port 2223; why the apply-time sshd check is soft rather than a blocking
  retry (F1); the dead-man liveness contract; the stable path.
- Append a resolution note to the RFC pointing at this plan and the ADR.
- Logseq: orchestration record + journal entry + one concept page (see the
  Orchestrator namespace).

## 5. Non-goals / cross-repo

- C1 (`host-relinquish` flush after `networkctl reload`), C2 (host watcher),
  C3 (`host-cutover` stable-path poll) are the bootstrap repo's work.
- Do not deploy or rebuild the image from this session; the RFC rollout is a
  separate operator-gated step.
- Do not add `profile`/`appliedAt`/`handoff` to `status --json` here; that is
  tracked separately and is not needed for R1–R4.

## 6. Definition of done

- R1–R4 implemented as above.
- All four checks build with `--impure`; new pure cases pass.
- `NikolaiGogol_inner` evaluates with `services.openssh.ports = [2223]` and the
  applier in `environment.systemPackages`.
- ADR + RFC note written; Logseq journal and concept page filed.
- No commit (the session has no git binary); leave the tree for the operator.
