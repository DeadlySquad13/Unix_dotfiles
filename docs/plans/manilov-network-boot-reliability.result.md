# Result — `manilov-network` boot reliability (image side)

**Task:** `MANILOV-MVP-001` / `MANILOV-MVP-001-BOOTREL`
**Plan:** [`manilov-network-boot-reliability.md`](./manilov-network-boot-reliability.md)
**ADR:** [`docs/adr/0012-manilov-container-sshd-and-boot-ordering.md`](../adr/0012-manilov-container-sshd-and-boot-ordering.md)
**Status:** implementation complete; independent verifier PASS after the
second pass closed the reported check-coverage gaps. Plan flipped to
`implemented / verified locally`; deployment remains operator-gated.

Scope was `Unix_dotfiles` image side only (R1–R4). No deploy, no remote host,
no commit, no Logseq writes.

## Files changed

| File | Change |
| --- | --- |
| `modules/nixos/services/manilov-network/default.nix` | R1/R3/R4: `sshdPort` option (default `2223`), `MANILOV_SSHD_PORT` in `serviceEnvironment`, `environment.systemPackages = [ cfg.package ]`. |
| `packages/manilov-network/manilov-network.sh` | R1: `probe_health strict\|soft`, port-aware `sshd_listening` (fallback default `2223`), apply=soft / confirm+watchdog=strict. R2: `deadman_is_live`, env-passing + liveness poll in `arm_deadman`, `rearm_deadman`, unconfirmed no-op re-arm/rollback in `apply`, deadline/re-arm enforcement in `watchdog`, fresh strict probe in `confirm`, `deadmanLive` in JSON and text status. Fail closed on missing `appliedAt`/`confirmDeadline` in the unconfirmed apply no-op. |
| `modules/nixos/services/manilov-network/schema/status.schema.json` | Added `deadmanLive` boolean (schema has `additionalProperties: false`). |
| `systems/x86_64-docker/NikolaiGogol/default.nix` | Added `services.openssh.ports = [ 2223 ];`. |
| `systems/x86_64-linux/NikolaiGogol_inner/default.nix` | Added `services.openssh.ports = [ 2223 ];`. |
| `tests/fixtures/manilov/fake-bin/ss` | Simulates the image listener on port `2223` by default (`MANILOV_FAKE_SSHD_PORT` overrides); deliberately independent of the probe's `MANILOV_SSHD_PORT` so the probe can miss. |
| `tests/fixtures/manilov/fake-bin/systemctl` | Answers `show -p ActiveState --value` and `is-active`; `MANILOV_FAKE_SYSTEMD_INACTIVE=1` flips to inactive; keeps logging. |
| `tests/fixtures/manilov/fake-bin/systemd-run` | Keeps logging; `MANILOV_FAKE_SYSTEMD_RUN_FAIL=1` exits 1. |
| `tests/fixtures/manilov/netlink-terra-sshd-late.json` | New: `netlink-terra.json` with `"sshd": false`. |
| `checks/manilov-network-contract/default.nix` | Asserts `sshdPort == 2223`, applier in `environment.systemPackages`, `MANILOV_SSHD_PORT == "2223"`. |
| `checks/manilov-network-parity/default.nix` | Compares `services.openssh.ports` from both nodes and requires `[ 2223 ]` when both evaluate; every fallback branch that uses an evaluated node now also requires that node's ports `== [ 2223 ]` and fails with a clear message otherwise. |
| `checks/manilov-network-pure/default.nix` | Added 8 cases: soft-sshd apply, `deadmanLive` true→false, watchdog expiry, watchdog re-arm, systemd dead-man env, non-fixture `ss` match/miss, apply no-op re-arm, apply no-op expiry. Added kill/reap helpers and a derive-if-absent step for the late fixture. |
| `docs/adr/0012-manilov-container-sshd-and-boot-ordering.md` | Corrected the sshd unit wording to the socket-activated `sshd.socket` / `sshd@.service` (ordering argument unchanged). |
| `docs/plans/manilov-network-boot-reliability.md` | Corrected F1 to name `sshd.socket` / `sshd@.service` and `after=["sshd.socket"]`. |
| `docs/plans/manilov-network-boot-reliability.result.md` | This manifest. |

## Commands run and results

```sh
nix build --impure --no-link --print-out-paths .#packages.x86_64-linux.manilov-network
# -> /nix/store/nmvjyp1g8skf2hqyb4kj9gy01wr2nnjv-manilov-network
# (writeShellApplication + ShellCheck passed)

nix build --impure --no-link --print-out-paths \
  .#checks.x86_64-linux.manilov-network-contract \
  .#checks.x86_64-linux.manilov-network-pure \
  .#checks.x86_64-linux.manilov-network-parity \
  .#checks.x86_64-linux.manilov-network-no-host-literals
# -> /nix/store/gma7i8kkkicpnldwjyb4qzffj43fxgpr-manilov-network-contract
# -> /nix/store/bbvnpadqdph5jmq9dsc157dq0a2yab4j-manilov-network-pure
# -> /nix/store/hvq11div1xbch4vbqpih2ky3ap9ig2wd-manilov-network-parity
# -> /nix/store/pina5f84rg4k05pva5sq34b61ldr96p1-manilov-network-no-host-literals
# All four built successfully.

nix eval --impure --json '.#nixosConfigurations.NikolaiGogol_inner.config.services.openssh.ports'
# -> [2223]

nix eval --impure --raw '.#nixosConfigurations.NikolaiGogol_inner.config.systemd.services.manilov-network.environment.MANILOV_SSHD_PORT'
# -> 2223
```

Pure-check build log confirmed the new cases ran and passed:

- `soft-sshd-apply -> exit 0`; state phase `unconfirmed`, health `degraded`,
  `healthChecks[sshd].status == degraded`.
- `deadmanLive` `true` after a process-backend apply and `false` after killing
  the recorded PID.
- `watchdog-expiry -> exit 0`; `watchdog: unconfirmed deadline passed; rolling
  back`; phase `rolled-back`, `handoff.reason == deadman`.
- `watchdog-rearm -> exit 0`; `watchdog: dead-man not live; re-arming for 300s`;
  new live `process:` unit, `deadmanLive == true`.
- Systemd case: fake `systemd-run` log contained `--setenv=MANILOV_IMAGE_ID=` and
  `--setenv=MANILOV_ALLOWED_SELECTORS=`; `deadmanLive == true`.
- Non-fixture `ss` branch (no `--netlink-fixture`, `MANILOV_FAKE_NETLINK` drives
  the fake `ip`): probing `2223` reached `unconfirmed`/`pass` with `sshd=pass`;
  probing `2224` reached `unconfirmed`/`degraded` with `sshd=degraded`.
- `apply-noop-rearm -> exit 0`; `apply no-op: dead-man not live; re-arming for
  299s`; new live `process:` unit, `deadmanLive == true`, `appliedAt` unchanged.
- `apply-noop-expired -> exit 10`; `apply no-op: unconfirmed deadline passed;
  rolling back`; phase `rolled-back`, `handoff.reason == deadman`.

The contract output included `sshdPort: 2223` and `MANILOV_SSHD_PORT: 2223`.
The parity output reported
`parity: identical (docker NikolaiGogol vs NikolaiGogol_inner), services.openssh.ports=[ 2223 ]`
and `openssh.ports: [2223]`.

## Verifier follow-up fixes (second pass)

1. `checks/manilov-network-parity/default.nix`: the fallback branches now
   require the evaluated node's `services.openssh.ports == [ 2223 ]` and fail
   with a clear message otherwise; the primary both-evaluate branch is
   unchanged.
2. `manilov-network.sh`: `sshd_listening` fallback default changed from
   `${MANILOV_SSHD_PORT:-22}` to `${MANILOV_SSHD_PORT:-2223}`. The fake `ss`
   default is `2223`.
3. `checks/manilov-network-pure/default.nix`: added the non-fixture `ss` branch
   test (match on 2223, miss on 2224).
4. `checks/manilov-network-pure/default.nix`: added the apply no-op re-arm and
   expired-deadline cases.
5. `manilov-network.sh`: the unconfirmed apply no-op now fails closed
   (`perform_rollback deadman`, exit 10) when `appliedAt` or `confirmDeadline`
   is missing, matching the watchdog; `applied`/`applying` no-ops are unchanged.
6. ADR 0012 and plan F1 now name the socket-activated `sshd.socket` /
   `sshd@.service` units.
7. This manifest updated with the new cases and results.

## Deviations from the plan

1. **Zombie-aware liveness.** `deadman_is_live` still uses `kill -0` for
   `process:PID`, but also treats `/proc/PID/stat` state `Z` as not live. A
   killed dead-man can linger briefly as a zombie before reaping; a zombie
   cannot enforce the deadline, so this keeps `deadmanLive` truthful and makes
   the killed-PID case deterministic. This is an addition, not a weakening.
2. **Fake `ss` listener is decoupled from the probe port.** The fake `ss` prints
   the simulated image listener port (default `2223`, overridable with
   `MANILOV_FAKE_SSHD_PORT`), not the probe's `MANILOV_SSHD_PORT`. This is
   required to exercise a probe miss: setting `MANILOV_SSHD_PORT=2224` must not
   also move the fake listener, otherwise the miss case cannot exist.
3. **Pure check derives the late fixture if absent.** Nix's git-based flake
   source omits untracked files, so the newly created
   `netlink-terra-sshd-late.json` is not in the eval-time store snapshot. The
   pure check uses the checked-in file when present and otherwise generates the
   identical JSON from the tracked `netlink-terra.json`
   (`jq '.sshd = false'`). The checked-in file exists and matches that output.
4. **`arm_deadman` returns non-zero instead of `die 9`.** This lets the watchdog
   and the unconfirmed `apply` no-op roll back on a failed re-arm (fail closed),
   while `arm_and_record_deadman` and `extend` still translate failure to
   `die 9`. Behaviour for the normal path is unchanged.
5. **Apply no-op re-arm failure also fails closed.** The plan only required the
   watchdog to roll back when re-arm fails; the matching `unconfirmed` apply
   no-op does the same (rollback `deadman`, exit 10) for consistency.
6. **Defensive missing-state branches.** An `unconfirmed` state missing
   `appliedAt`/`confirmDeadline` rolls back (`reason=deadman`) in both the
   watchdog and the apply no-op rather than skipping enforcement.

No assertions were weakened to make checks pass.

## Known residual risks

- The process dead-man relies on `setsid` not forking under a non-interactive
  shell (no job control), so `$!` is the process verified with `kill -0`. An
  interactive/setsid-forking context would differ; the systemd backend is the
  production default.
- `systemd-run` liveness is polled for ~2 s; a very slow manager could fall
  through to the process backend. The process backend is still a live,
  deadline-enforcing dead-man, so this is a liveness/observability difference,
  not a safety hole.
- Confirm now probes live health; a datapath healthy at confirm but failing
  later is covered by the watchdog, leaving the existing small race window
  between confirm and the next watchdog tick.
- Adding `deadmanLive` is required by the strict status schema; any external
  consumer pinned to a pre-change copy of `status.schema.json` would reject the
  new field.
- The fake `ss` listener port is controlled by `MANILOV_FAKE_SSHD_PORT`, not
  `MANILOV_SSHD_PORT`; tests that expect the fake listener to follow the probe
  port must set the former explicitly.
- Host-side C1–C3 and the `@terra` cold-boot/restart/reboot drill remain
  bootstrap-repo/operator work; nothing was deployed or observed on a remote
  host here.
