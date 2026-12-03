# RFC — Shell completion for `jira-cli` profiles (`--profile`)

- **Status:** Proposed (RFC — not an accepted ADR)
- **Date:** 2026-11-26
- **Decision owner:** operator
- **Scope:** `modules/home/apps/development/jira-cli`,
  `modules/home/apps/cli-utility/invoke`; runtime consumer is
  `shared-scripts` (`jira.py`, `_features/packages/jira-search`).
- **Related:** `modules/home/apps/development/jira-cli/default.nix`,
  `modules/home/apps/cli-utility/invoke/default.nix`,
  `_scripts/jira.py`, `_features/packages/jira-search/src/dsomega_jira_search/profiles.py`.
- **Knowledge base:** repo-local RFC. Do not mirror this body into Logseq; a
  reporter/knowledge role may publish a short link after a decision.

## Summary

The `jira-cli` Home Manager module already defines profile **value**
completion: `_jira_search_complete` fills `COMPREPLY` from `JIRA_PROFILES`
when the previous word is `--profile`. It is registered only for the command
words `jira-search` and `jira.py`.

The primary interface, `invoke jira.search …`, is completed by a different
system: invoke's generated `_complete_invoke`. That function shells out to
`invoke --complete`, which by design completes task names, core options and
**option names**, but never option *values*.

Result: `invoke jira.search --profile <TAB>` produces no profile candidates
(or falls back to filename completion, because the registration uses
`-o default`). The same is true for the `i` alias and for `inv`.

This RFC records the gap and proposes three ways to close it. It does not
choose one; the design is still open.

## Current behaviour (verified in this checkout)

### The registry already exists

`modules/home/apps/development/jira-cli/default.nix` exports, as non-secret
session variables:

```nix
JIRA_PROFILES = lib.concatStringsSep " " profileValues;
JIRA_PROFILE_EXECUTABLES = lib.concatStringsSep " " executableNames;
```

`profileValues` contains full profile ids (`ds13-antiskuf-ASDRE`,
`rutube-AHUB`, …) **and** the shortcut variants (`ds13-antiskuf`,
`rutube`, …). `dsomega_jira_search.profiles.resolve()` accepts all of them,
plus `default` / the empty value (which falls back to
`JIRA_DEFAULT_PROFILE`). The registry carries ids and executable names only —
no token paths, token values or auth types.

### Direct executables get value completion

The module defines a Bash function and registers it for two command words:

```bash
_jira_search_complete() {
  local cur prev
  cur="${COMP_WORDS[COMP_CWORD]}"
  prev="${COMP_WORDS[COMP_CWORD-1]}"
  case "$prev" in
    --profile) COMPREPLY=( $(compgen -W "${JIRA_PROFILES:-}" -- "$cur") ); return 0 ;;
  esac
  case "$cur" in
    --profile=*) … ;;
  esac
  …
}
complete -F _jira_search_complete jira-search jira.py 2>/dev/null || true
```

So `jira.py search --profile <TAB>` and `jira-search search --profile <TAB>`
complete today. Two caveats:

- completion is keyed on the **command word**, so `python jira.py …` does not
  hit this function (the command word is `python`);
- `jira.py`/`jira-search` must be on `PATH` for the completion to be usable.

### `invoke` deliberately does not complete option values

`modules/home/apps/cli-utility/invoke/default.nix` does:

```bash
eval "$(invoke --print-completion-script bash)"   # defines _complete_invoke,
                                                  # registers `invoke inv`
complete -F _complete_alias i                     # alias `i` → invoke
```

`_complete_invoke` calls `invoke --complete -- ${COMP_WORDS[*]}`. In invoke
3.0.3 (`invoke/completion/complete.py`) the relevant branch is:

```python
if context.flags[tail].takes_value:
    debug("Found, and it takes a value, so no completion")
    pass
```

i.e. for a flag that takes a value, invoke intentionally emits nothing and
lets the shell's default completion (usually filenames) run. If the token is
not flag-like, invoke prints **task names** — so a partially typed
`--profile ds<TAB>` (no space) offers task names, not profiles.

This is not a bug in the module; it is invoke's documented completion model.

### Simulation of the missing wiring

A wrapper that handles `--profile` and delegates everything else to
`_complete_invoke` was simulated against `COMP_WORDS` (function body only;
not wired into a real shell):

```text
invoke jira.search --profile ''        -> ds13-antiskuf-ASDRE ds13-finding-work-FJDRE rutube-AHUB ds13-antiskuf ds13-finding-work
invoke jira.search --profile ds13-     -> ds13-antiskuf-ASDRE ds13-finding-work-FJDRE ds13-antiskuf ds13-finding-work
invoke jira.search --profile=ds13-     -> --profile=ds13-antiskuf-ASDRE --profile=… (prefix preserved)
invoke -r . jira.search --profile ''   -> profiles (the '.' after -r is ignored)
invoke jira.profiles ''               -> falls through to _complete_invoke
```

End-to-end verification was **not** possible in the build sandbox: its
`~/.invoke.yaml` points at a store path that does not exist there, so
`invoke --complete` cannot load the `tasks` collection. The invoke completion
source was read directly instead.

## Problem statement

A user reasonably expects `invoke jira.search --profile <TAB>` to list the
profiles that `invoke jira.profiles` prints, because both surfaces accept the
same `--profile` value and both are "the jira CLI". Today they differ:
runtime acceptance is complete (`resolve()` validates against the registry),
but shell discovery is only wired for two command words that are not the
primary interface.

## Goals

- `invoke`, `inv`, and `i` complete `--profile` values from `JIRA_PROFILES`
  for the tasks that accept the flag.
- Both `--profile <TAB>` and `--profile=<TAB>` are supported.
- No new source of truth: completion must read the existing exported registry,
  so adding a profile in Nix updates completion automatically.
- Everything else about invoke completion is unchanged (task names, core
  options, option names, `-o default` fallback).
- No secret data involved; only the already-exported ids/names.

## Non-goals

- Completing issue keys, JQL, statuses, projects, or other values. Those are
  not exported by the module and are not part of this RFC.
- Changing `jira.py` / `jira-search` runtime semantics. `resolve()` and the
  typo error message ("unknown profile …; available: …") stay as the authority.
- zsh/fish completion parity. This RFC is Bash-only unless the operator wants
  otherwise (see Open questions).
- Auto-selecting or rewriting a profile. Completion only suggests values.

## Options

### Option 0 — Document the current split (do nothing)

Leave the implementation as is and document that profile completion is
available for `jira.py`/`jira-search`, while `invoke` users can run
`invoke jira.profiles` or rely on `JIRA_DEFAULT_PROFILE`.

- **Pros:** zero risk; no cross-module coupling; the runtime already validates
  typos and prints the available values.
- **Cons:** the primary interface stays behind the direct executable; the
  expectation gap remains.

### Option 1 — Wrap the invoke completion from the jira-cli module

Define `_jira_invoke_complete` in the jira-cli module: detect a `jira.*` task
token, complete `--profile` from `JIRA_PROFILES`, otherwise delegate to
`_complete_invoke "$@"`. Register it for `invoke inv i`.

Sketch:

```bash
_jira_invoke_complete() {
  local cur="${COMP_WORDS[COMP_CWORD]}" prev="${COMP_WORDS[COMP_CWORD-1]}"
  local task="" w
  for w in "${COMP_WORDS[@]:1:COMP_CWORD-1}"; do
    case "$w" in jira.*) task="$w"; break ;; esac
  done
  case "$task" in
    jira.search|jira.list|jira.view|jira.comments|jira.open|jira.edit|jira.copy|jira.refresh)
      case "$prev" in
        --profile) COMPREPLY=( $(compgen -W "${JIRA_PROFILES:-}" -- "$cur") ); return 0 ;;
      esac
      case "$cur" in
        --profile=*)
          local value="${cur#--profile=}"
          COMPREPLY=( $(compgen -W "${JIRA_PROFILES:-}" -- "$value") )
          COMPREPLY=( "${COMPREPLY[@]/#/--profile=}" )
          return 0 ;;
      esac ;;
  esac
  _complete_invoke "$@"
}
complete -F _jira_invoke_complete invoke inv i
```

- **Pros:** smallest patch; keeps the value logic next to the registry
  definition; one wrapper handles both bare and `--flag=value` forms.
- **Cons:** `programs.bash.bashrcExtra` is concatenated across modules and for
  a given command **the last `complete` registration wins**. Today
  `cli-utility/invoke` sorts before `development/jira-cli`, so the jira
  registration would probably win — but that is import-order-dependent and
  would silently regress if module order changes. It also overrides the
  existing `i` registration, so the `_complete_alias` line in the invoke
  module becomes dead/redundant. If `_complete_invoke` is absent (invoke
  module disabled), the fallback should be guarded with `declare -F`.

### Option 2 — Give the invoke module a value-completion hook (recommended)

Keep invoke's generated completion, but route it through a small dispatcher
that asks an optional collection hook first:

`modules/home/apps/cli-utility/invoke/default.nix`:

```bash
eval "$(invoke --print-completion-script bash)"
_complete_invoke_dispatch() {
  if declare -F _invoke_value_complete >/dev/null &&
     _invoke_value_complete "$@"; then
    return 0
  fi
  _complete_invoke "$@"
}
complete -F _complete_invoke_dispatch -o default invoke inv i
```

`modules/home/apps/development/jira-cli/default.nix` provides the hook
(same body as Option 1, named `_invoke_value_complete`, returning 1 when it
did not handle the word).

- **Pros:** order-independent — the dispatcher is defined by the module that
  owns invoke, and the hook is looked up at completion time; no duplicate
  `complete` registrations; the hook name is generic, so future collections
  can complete their own values; `i` is handled in one place.
- **Cons:** two modules change; the invoke module grows a generic extension
  point for one current consumer; slightly more moving parts than Option 1.

### Option 3 — Add an env-var / alias shortcut instead of value completion

Skip Bash value completion and reduce typing another way, e.g. a short
`j` helper or a documented `JIRA_DEFAULT_PROFILE` workflow per shell.

- **Pros:** simplest runtime; no completion ordering concerns; works in any
  shell.
- **Cons:** does not answer "show me the profiles on `<TAB>`"; adds another
  interface to keep consistent; `JIRA_DEFAULT_PROFILE` is already available,
  so the marginal gain is small.

## Recommendation

No recommendation is firm yet. If the operator decides profile completion on
`invoke` is worth having, **Option 2** is the robust default (no ordering
dependency); **Option 1** is an acceptable minimal patch if the module order
is treated as stable and the redundant `i` registration is removed. If the
gap is judged acceptable, **Option 0** plus a README/guide note is the
lowest-risk outcome.

## Compatibility and testing (for whichever option)

- `nix-instantiate --parse` on the changed modules.
- Evaluate `programs.bash.bashrcExtra` for a host that enables both modules
  and confirm the `complete` registrations and their order.
- Unit-test the Bash function by sourcing it and setting `COMP_WORDS` /
  `COMP_CWORD`, as in the simulation above; assert:
  - `invoke jira.search --profile ''` → all `JIRA_PROFILES` values;
  - `--profile=ds13-` → prefix preserved;
  - `invoke -r . jira.search --profile ''` → profiles;
  - `invoke jira.profiles ''` and `invoke jira.search --mine ''` → delegate to
    `_complete_invoke`;
  - a non-jira task → delegate unchanged.
- Manual check after `home-manager switch` in a **new** shell
  (`home.sessionVariables` must be loaded): `invoke jira.search --profile <TAB>`,
  `i jira.search --profile <TAB>`, `jira.py search --profile <TAB>`.
- Regression check: `invoke --list`, `invoke jira.search -h`, and
  `invoke jira.profiles` still behave as before.

## Risks

- **Registration order** (Option 1): last `complete` wins; a later module or a
  future refactor could silently disable profile completion.
- **Filename fallback:** invoke's registration uses `-o default`; after
  `--profile ` the shell may propose filenames even when the wrapper returns
  no candidates. This is pre-existing invoke behaviour, not introduced here.
- **Stale environment:** completion reads `JIRA_PROFILES`; a shell started
  before `home-manager switch` (or before the module was enabled) will have no
  registry.
- **Shortcut noise:** the registry includes shortcuts, so completion shows
  both `ds13-antiskuf` and `ds13-antiskuf-ASDRE`. This matches `resolve()`;
  filtering to full ids would require a second export.
- **Shell coverage:** only Bash is addressed. zsh/fish users get nothing new.

## Open questions

1. Is profile completion on `invoke` worth the cross-module wiring at all, or
   is "run `invoke jira.profiles`" sufficient (Option 0)?
2. If implemented: Option 1 (one module, order caveat) or Option 2 (hook, two
   modules, order-independent)?
3. Should completion show shortcut variants too, or only full profile ids
   (and would that argue for a separate `JIRA_PROFILE_IDS` export)?
4. Should the same completion be registered for `jira.py` when invoked as
   `python jira.py …`? (Hard to do reliably; likely out of scope.)
5. Do zsh/fish matter for these hosts, and do they warrant generated
   completion files instead of a Bash function?
6. Where should the user-facing note live if Option 0 wins — this RFC, the
   `jira-search` README, or the `adding-jira-project` skill?

## References

- `modules/home/apps/development/jira-cli/default.nix`
  - `home.sessionVariables` (`JIRA_PROFILES`, `JIRA_PROFILE_EXECUTABLES`)
  - `programs.bash.bashrcExtra` (`_jira_search_complete`,
    `complete -F _jira_search_complete jira-search jira.py`)
- `modules/home/apps/cli-utility/invoke/default.nix`
  - `eval "$(invoke --print-completion-script bash)"`,
    `complete -F _complete_alias i`
- `_scripts/jira.py` — invoke task facade (`search`, `list`, `view`,
  `comments`, `open`, `edit`, `copy`, `refresh`, `profiles`).
- `_scripts/_features/packages/jira-search/src/dsomega_jira_search/cli.py` —
  argparse `--profile` option and dispatch.
- `_scripts/_features/packages/jira-search/src/dsomega_jira_search/profiles.py`
  — `available_profiles()`, `resolve()`, env-var registry contract.
- invoke 3.0.3 `invoke/completion/complete.py` — "flag that takes a value …
  no completion" branch.
