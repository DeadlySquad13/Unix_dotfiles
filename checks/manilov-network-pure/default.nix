{
  pkgs,
  lib,
  ...
}: let
  package = pkgs.callPackage ../../packages/manilov-network {};
  fixtures = ../../tests/fixtures/manilov;
in
  pkgs.runCommand "manilov-network-pure" {
    nativeBuildInputs = [
      package
      pkgs.bash
      pkgs.coreutils
      pkgs.gnused
      pkgs.gnugrep
      pkgs.jq
      pkgs.util-linux
    ];
  } ''
    set -euo pipefail

    work=$(mktemp -d)
    trap 'rm -rf "$work"' EXIT

    # Copy the fixtures into the writable sandbox so the fake-bin shebangs can
    # be rewritten to store paths (the build sandbox has no /usr/bin/env) and
    # so smoke.sh's own `here/fake-bin` injection points at the patched copies.
    fixtures="$work/fixtures"
    cp -r ${fixtures}/. "$fixtures/"
    chmod -R u+w "$fixtures"
    patchShebangs "$fixtures/fake-bin"

    # netlink-terra-sshd-late.json mirrors netlink-terra.json with sshd
    # disabled. The eval-time flake source only carries git-tracked files, so
    # derive it from the tracked base fixture when the checked-in copy is not
    # present in the store snapshot.
    if [ ! -f "$fixtures/netlink-terra-sshd-late.json" ]; then
      jq '.sshd = false' "$fixtures/netlink-terra.json" > "$fixtures/netlink-terra-sshd-late.json"
    fi

    pkg_bin=${lib.escapeShellArg "${package}/bin/manilov-network"}
    runner="$work/manilov-network"
    sed "s|^export PATH=\"|export PATH=\"$fixtures/fake-bin:|" "$pkg_bin" > "$runner"
    chmod +x "$runner"

    export PATH="$fixtures/fake-bin:$PATH"
    export MANILOV_DEADMAN_BACKEND=process
    export MANILOV_FAKE_NFT_RULESET="$fixtures/nft-host-permit.json"

    run_case() {
      local name="$1"
      local expected="$2"
      shift 2
      printf '\n[case] %s (expect %s)\n' "$name" "$expected"
      set +e
      "$@"
      local rc=$?
      set -e
      printf '[case] %s -> exit %s\n' "$name" "$rc"
      if [ "$rc" -ne "$expected" ]; then
        printf 'FAIL: %s expected %s got %s\n' "$name" "$expected" "$rc" >&2
        exit 1
      fi
    }

    new_root() {
      local name="$1"
      local marker="$2"
      local root="$work/$name"
      mkdir -p "$root/etc/manilov" "$root/run/manilov-network" "$root/var/lib/manilov-network"
      cp "$fixtures/$marker" "$root/etc/manilov/marker.json"
      printf '%s' "$root"
    }

    # Kill the recorded process dead-man (and its sleep child) for a sandbox.
    # The systemd backend records a unit name, not a PID, so it is a no-op there.
    kill_deadman() {
      local root="$1"
      local state="$root/var/lib/manilov-network/state.json"
      if [ -f "$state" ]; then
        local unit
        unit=$(jq -r '.deadmanUnit // empty' "$state")
        case "$unit" in
          process:*)
            local pid="''${unit#process:}"
            if [ -n "$pid" ]; then
              kill -- "-$pid" 2>/dev/null || kill "$pid" 2>/dev/null || true
            fi
            ;;
        esac
      fi
      rm -f "$root/run/manilov-network/deadman.pid"
    }

    # Poll status until the dead-man is no longer live (or time out). A killed
    # process can linger briefly as a zombie before it is reaped.
    expect_deadman_dead() {
      local root="$1"
      local i=0
      while [ "$i" -lt 30 ]; do
        if [ "$("$runner" status --json --root "$root" | jq -r '.deadmanLive')" != "true" ]; then
          return 0
        fi
        i=$((i + 1))
        sleep 0.1
      done
      return 1
    }

    # 1/2. The checked-in smoke script (terra lifecycle, salt check+plan).
    export MANILOV_NETWORK_BIN="$pkg_bin"
    run_case smoke-terra 0 bash "$fixtures/smoke.sh" terra
    run_case smoke-salt 0 bash "$fixtures/smoke.sh" salt

    # 2c. host-permit fixture shapes: ip -> 0, inet -> 0, no-drop -> 7,
    # dual-partial -> 7, dual-ok -> 0.
    export MANILOV_FAKE_NFT_RULESET="$fixtures/nft-host-permit.json"
    run_case host-permit-ip 0 "$runner" host-permit
    export MANILOV_FAKE_NFT_RULESET="$fixtures/nft-host-permit-inet.json"
    run_case host-permit-inet 0 "$runner" host-permit
    export MANILOV_FAKE_NFT_RULESET="$fixtures/nft-host-permit-no-drop.json"
    run_case host-permit-no-drop 7 "$runner" host-permit
    export MANILOV_FAKE_NFT_RULESET="$fixtures/nft-host-permit-dual-drop.json"
    run_case host-permit-dual-partial 7 "$runner" host-permit
    export MANILOV_FAKE_NFT_RULESET="$fixtures/nft-host-permit-dual-drop-ok.json"
    run_case host-permit-dual-ok 0 "$runner" host-permit
    export MANILOV_FAKE_NFT_RULESET="$fixtures/nft-host-permit.json"

    # 3. Bad selector digest is a marker/digest error (exit 3).
    root=$(new_root bad-digest bad-digest.json)
    run_case check-bad-digest 3 "$runner" check \
      --root "$root" --marker /etc/manilov/marker.json

    # 4. A consumer marker may not apply (exit 12).
    root=$(new_root consumer consumer.json)
    run_case apply-consumer 12 "$runner" apply \
      --root "$root" --marker /etc/manilov/marker.json

    # 5. Confirm outside the unconfirmed phase is refused (exit 11).
    root=$(new_root confirm-wrong terra.json)
    run_case confirm-wrong-phase 11 "$runner" confirm \
      --root "$root" --marker /etc/manilov/marker.json

    # 6. Extend past maxConfirmDeadline is a usage error (exit 2). Build a
    # real unconfirmed bridge state first with the fake tools.
    root=$(new_root extend-901 terra.json)
    "$runner" apply --root "$root" --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json" >/dev/null
    phase=$("$runner" status --json --root "$root" | jq -r .phase)
    if [ "$phase" != "unconfirmed" ]; then
      printf 'FAIL: extend-901 setup expected phase unconfirmed, got %s\n' "$phase" >&2
      exit 1
    fi
    run_case extend-901 2 "$runner" extend --to 901 \
      --root "$root" --marker /etc/manilov/marker.json
    if [ -f "$root/run/manilov-network/deadman.pid" ]; then
      kill "$(cat "$root/run/manilov-network/deadman.pid")" 2>/dev/null || true
    fi

    # 9. Soft sshd at apply: a bridge apply whose sshd is not listening yet
    # records health=degraded (never fail) and reaches unconfirmed.
    root=$(new_root soft-sshd terra.json)
    run_case soft-sshd-apply 0 "$runner" apply --root "$root" \
      --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra-sshd-late.json"
    state="$root/var/lib/manilov-network/state.json"
    if [ "$(jq -r .phase "$state")" != "unconfirmed" ]; then
      printf 'FAIL: soft-sshd expected phase unconfirmed, got %s\n' "$(jq -r .phase "$state")" >&2
      exit 1
    fi
    if [ "$(jq -r .health "$state")" != "degraded" ]; then
      printf 'FAIL: soft-sshd expected health degraded, got %s\n' "$(jq -r .health "$state")" >&2
      exit 1
    fi
    if ! jq -e '.healthChecks[] | select(.name == "sshd" and .status == "degraded")' "$state" >/dev/null; then
      printf 'FAIL: soft-sshd expected an sshd check with status degraded\n' >&2
      exit 1
    fi
    kill_deadman "$root"

    # 10. deadmanLive tracks the proven process dead-man, not the recorded intent.
    root=$(new_root deadman-live terra.json)
    "$runner" apply --root "$root" --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json" >/dev/null
    live=$("$runner" status --json --root "$root" | jq -r '.deadmanLive')
    if [ "$live" != "true" ]; then
      printf 'FAIL: deadmanLive expected true after apply, got %s\n' "$live" >&2
      exit 1
    fi
    kill_deadman "$root"
    if ! expect_deadman_dead "$root"; then
      printf 'FAIL: deadmanLive still true after killing the process dead-man\n' >&2
      exit 1
    fi

    # 11. Watchdog enforces the confirm deadline. Kill the dead-man first so the
    # watchdog (not the timer) performs the rollback, then wait past 1s.
    root=$(new_root watchdog-expiry terra.json)
    MANILOV_CONFIRM_DEADLINE=1 "$runner" apply --root "$root" \
      --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json" >/dev/null
    kill_deadman "$root"
    sleep 2
    run_case watchdog-expiry 0 "$runner" watchdog --root "$root" \
      --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json"
    state="$root/var/lib/manilov-network/state.json"
    if [ "$(jq -r .phase "$state")" != "rolled-back" ]; then
      printf 'FAIL: watchdog-expiry expected phase rolled-back, got %s\n' "$(jq -r .phase "$state")" >&2
      exit 1
    fi
    if [ "$(jq -r '.handoff.reason // empty' "$state")" != "deadman" ]; then
      printf 'FAIL: watchdog-expiry expected handoff.reason=deadman, got %s\n' "$(jq -r '.handoff.reason // empty' "$state")" >&2
      exit 1
    fi

    # 12. Watchdog re-arms a missing dead-man while confirm time remains.
    root=$(new_root watchdog-rearm terra.json)
    "$runner" apply --root "$root" --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json" >/dev/null
    old_unit=$(jq -r '.deadmanUnit // empty' "$root/var/lib/manilov-network/state.json")
    kill_deadman "$root"
    if ! expect_deadman_dead "$root"; then
      printf 'FAIL: watchdog-rearm setup: dead-man still live after kill\n' >&2
      exit 1
    fi
    run_case watchdog-rearm 0 "$runner" watchdog --root "$root" \
      --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json"
    new_unit=$(jq -r '.deadmanUnit // empty' "$root/var/lib/manilov-network/state.json")
    if [ "$new_unit" = "$old_unit" ] || [ -z "$new_unit" ]; then
      printf 'FAIL: watchdog-rearm did not arm a new dead-man (old=%s new=%s)\n' "$old_unit" "$new_unit" >&2
      exit 1
    fi
    live=$("$runner" status --json --root "$root" | jq -r '.deadmanLive')
    if [ "$live" != "true" ]; then
      printf 'FAIL: watchdog-rearm expected deadmanLive=true, got %s\n' "$live" >&2
      exit 1
    fi
    kill_deadman "$root"

    # 13. Systemd dead-man backend: the transient unit receives the marker env
    # and status reports a live dead-man.
    log="$work/systemd-run.log"
    : > "$log"
    root=$(new_root systemd-deadman terra.json)
    MANILOV_DEADMAN_BACKEND=systemd MANILOV_FAKE_LOG="$log" \
      "$runner" apply --root "$root" \
      --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json" >/dev/null
    if ! grep -q -- '--setenv=MANILOV_IMAGE_ID=' "$log"; then
      printf 'FAIL: systemd-run missing --setenv=MANILOV_IMAGE_ID=\n' >&2
      exit 1
    fi
    if ! grep -q -- '--setenv=MANILOV_ALLOWED_SELECTORS=' "$log"; then
      printf 'FAIL: systemd-run missing --setenv=MANILOV_ALLOWED_SELECTORS=\n' >&2
      exit 1
    fi
    live=$("$runner" status --json --root "$root" | jq -r '.deadmanLive')
    if [ "$live" != "true" ]; then
      printf 'FAIL: systemd dead-man expected deadmanLive=true, got %s\n' "$live" >&2
      exit 1
    fi

    # 14. Non-fixture sshd probe uses the fake `ss` binary (MANILOV_FAKE_NETLINK
    # drives the fake `ip`; no --netlink-fixture is passed). The fake `ss`
    # simulates the image listener on 2223, so probing 2223 passes and probing
    # 2224 degrades (soft) while still reaching unconfirmed.
    export MANILOV_FAKE_NETLINK="$fixtures/netlink-terra.json"

    root=$(new_root ss-branch-match terra.json)
    MANILOV_SSHD_PORT=2223 "$runner" apply --root "$root" \
      --marker /etc/manilov/marker.json >/dev/null
    state="$root/var/lib/manilov-network/state.json"
    if [ "$(jq -r .phase "$state")" != "unconfirmed" ] || [ "$(jq -r .health "$state")" != "pass" ]; then
      printf 'FAIL: ss-branch-match expected unconfirmed/pass, got %s/%s\n' \
        "$(jq -r .phase "$state")" "$(jq -r .health "$state")" >&2
      exit 1
    fi
    if ! jq -e '.healthChecks[] | select(.name == "sshd" and .status == "pass")' "$state" >/dev/null; then
      printf 'FAIL: ss-branch-match expected sshd pass\n' >&2
      exit 1
    fi
    kill_deadman "$root"

    root=$(new_root ss-branch-miss terra.json)
    MANILOV_SSHD_PORT=2224 "$runner" apply --root "$root" \
      --marker /etc/manilov/marker.json >/dev/null
    state="$root/var/lib/manilov-network/state.json"
    if [ "$(jq -r .phase "$state")" != "unconfirmed" ] || [ "$(jq -r .health "$state")" != "degraded" ]; then
      printf 'FAIL: ss-branch-miss expected unconfirmed/degraded, got %s/%s\n' \
        "$(jq -r .phase "$state")" "$(jq -r .health "$state")" >&2
      exit 1
    fi
    if ! jq -e '.healthChecks[] | select(.name == "sshd" and .status == "degraded")' "$state" >/dev/null; then
      printf 'FAIL: ss-branch-miss expected sshd degraded\n' >&2
      exit 1
    fi
    kill_deadman "$root"

    unset MANILOV_FAKE_NETLINK

    # 15. Apply no-op re-arms a matching unconfirmed state without changing
    # appliedAt or confirmDeadline.
    root=$(new_root apply-noop-rearm terra.json)
    "$runner" apply --root "$root" --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json" >/dev/null
    state="$root/var/lib/manilov-network/state.json"
    old_unit=$(jq -r '.deadmanUnit // empty' "$state")
    old_applied=$(jq -r '.appliedAt // empty' "$state")
    kill_deadman "$root"
    if ! expect_deadman_dead "$root"; then
      printf 'FAIL: apply-noop-rearm setup: dead-man still live after kill\n' >&2
      exit 1
    fi
    run_case apply-noop-rearm 0 "$runner" apply --root "$root" \
      --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json"
    new_unit=$(jq -r '.deadmanUnit // empty' "$state")
    new_applied=$(jq -r '.appliedAt // empty' "$state")
    case "$new_unit" in
      process:*) ;;
      *)
        printf 'FAIL: apply-noop-rearm expected a process dead-man, got %s\n' "$new_unit" >&2
        exit 1
        ;;
    esac
    if [ "$new_unit" = "$old_unit" ]; then
      printf 'FAIL: apply-noop-rearm did not arm a new dead-man (still %s)\n' "$new_unit" >&2
      exit 1
    fi
    if [ "$new_applied" != "$old_applied" ]; then
      printf 'FAIL: apply-noop-rearm changed appliedAt (%s -> %s)\n' "$old_applied" "$new_applied" >&2
      exit 1
    fi
    live=$("$runner" status --json --root "$root" | jq -r '.deadmanLive')
    if [ "$live" != "true" ]; then
      printf 'FAIL: apply-noop-rearm expected deadmanLive=true, got %s\n' "$live" >&2
      exit 1
    fi
    kill_deadman "$root"

    # 16. Apply no-op fails closed when the confirm deadline has already passed.
    root=$(new_root apply-noop-expired terra.json)
    MANILOV_CONFIRM_DEADLINE=1 "$runner" apply --root "$root" \
      --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json" >/dev/null
    kill_deadman "$root"
    sleep 2
    run_case apply-noop-expired 10 "$runner" apply --root "$root" \
      --marker /etc/manilov/marker.json \
      --netlink-fixture "$fixtures/netlink-terra.json"
    state="$root/var/lib/manilov-network/state.json"
    if [ "$(jq -r .phase "$state")" != "rolled-back" ]; then
      printf 'FAIL: apply-noop-expired expected phase rolled-back, got %s\n' "$(jq -r .phase "$state")" >&2
      exit 1
    fi
    if [ "$(jq -r '.handoff.reason // empty' "$state")" != "deadman" ]; then
      printf 'FAIL: apply-noop-expired expected handoff.reason=deadman, got %s\n' "$(jq -r '.handoff.reason // empty' "$state")" >&2
      exit 1
    fi

    # 7/8. Help and version are clean exits and carry the expected strings.
    run_case help 0 "$runner" --help
    run_case version 0 "$runner" --version
    "$runner" --help | grep -q 'Usage: manilov-network'
    "$runner" --help | grep -q 'Exit codes:'
    "$runner" --version | grep -q 'manilov-network 1.0.0'

    echo "manilov-network pure cases OK" > "$out"
  ''
