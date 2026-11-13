# Release policy

## The one rule

> **A version may not be bumped until the version before it is tagged.**

Enforced by `make check-release-discipline`. Not advice — `make ci` fails.

## Why it exists

On 2026-09-12 the manifest version moved **seventeen times in one day** and produced
**two tags**. Fifteen of those bumps were not releases: they were commits wearing a
version number, and for each of them `README.md` told users to
`git clone --branch v<current>` against a tag that did not exist.

The cause was not carelessness. **This project had no release process** — no `make`
target, no policy, no checklist — while on this distribution channel the manifest
version *is* the delivery trigger: `claude plugin update` compares versions and
refetches. A content fix that needed to reach a user had no way to do it except to
impersonate a release. Given one lever, everything became that lever.

## How to work without bumping

**For development, load the working tree directly.** This is already in `README.md`
and needs no version at all:

```bash
claude --plugin-dir .        # the right mode for any session that changes this repo
```

On **opencode** the role and skill files are symlinked into
`~/.config/opencode/{agent,skills}/`, so repository edits are live with no step at
all. The asymmetry is worth knowing: opencode reads the working tree; Claude Code
installs a *copy* and needs either `--plugin-dir` or a published version.

## Cutting a release

A release is one coherent arc of work, not one commit. Today's seventeen bumps were
three stories — a rename, a vendored-skill cleanup, a ratchet and its challenge —
and should have been three releases.

1. Work on a branch. **Do not touch `version`.**
2. When the arc is done, bump `version` **once**, in the six places
   `tests/test_version_consistency.py` pins: `.claude-plugin/plugin.json`,
   `README.md` (`releases/tag/vX` and `--branch vX`), `AGENTS.md` (`(vX, MIT)` and
   the open-items heading), `references/system-map.md`, `docs/overview.md`.
3. Write the `## [X]` CHANGELOG entry. Say what changed **and what it cost**; this
   project's CHANGELOG records withdrawn claims as readily as shipped ones.
4. **Stage everything**, then commit, then **tag** — in that order:
   ```bash
   git add -A
   git commit -m "…"
   git tag -a vX -m "vX — <the one-line story>"
   ```
   Stage before anything else: the residue gates read `git ls-files`, so an unstaged
   file is invisible to them and the run goes green having judged nothing.

   **If the release claims a host that needs live evidence** (Antigravity marked
   `supported`), the claim flip and the regenerated README table go into this commit
   (commit A) with the version bump and the CHANGELOG. Then, *before* tagging: run the
   live kit on A, commit the evidence record **alone** as commit B (it may touch
   nothing outside `references/host-evidence/`), and tag B. Any other order fails the
   gate, because evidence binds the exact commit it ran on. Full procedure:
   [release host evidence](../references/release-host-evidence.md).
5. **Now run `make ci`** — after the tag, not before. `test_release_tag_exists`
   checks that the tag the README names resolves, so a verification run that
   precedes the tag necessarily fails. *(Found the honest way: this document's
   first draft put `make ci` at step 4 and the gate refused the release that added
   it.)*

   **`make ci` runs alone, in its own command, and you read its exit status.**
   Then, as a *separate* command, push both:
   ```bash
   make ci                       # <- alone. Nothing after it on this line.
   git push origin main vX       # <- only after you have read the line above
   ```
   This is written out because the obvious shorthand destroys the check. See
   *"How v4.1.0 was pushed over a red tree"* below.
6. Publish the GitHub Release (`gh release create vX`). **Not enforced by any gate**
   — `make ci` is offline by design and cannot see the remote. It is a checklist
   item, written here rather than assumed.
7. **Read the REMOTE CI result.** `gh run list --limit 3` — then look at it.
   ```bash
   gh run list --limit 3          # status, conclusion, headSha
   gh run view <id> --log-failed  # when it is not "success"
   ```
   **Measured 2026-09-12: this workflow ran RED on four consecutive pushes and
   nobody noticed**, because only the local pipeline was being read. The cause was
   a genuine divergence a local run structurally cannot see —
   `actions/checkout@v4` clones shallow, so `check-open-defects` could not resolve
   a single closure sha and reported every honest receipt as forged.

   **A green local `make ci` is not evidence about the remote**, and the two
   differ in ways that matter: the runner has a different shell set, a different
   Python, and — until this was fixed — a different amount of git history.

8. **Check the GitHub About.** `gh repo view --json description,repositoryTopics`.

   It is outward-facing project state that **no gate in this repository can see**, because it does
   not live in the tree. Measured 2026-09-12: the description claimed *115* vendored skills against
   a measured 114, and the topic list still carried `kimi-code` — the runtime this plugin migrated
   off, four major versions earlier. Both had survived every sweep, because every sweep reads
   `git ls-files`.

   The same applies to everything else this project asserts about itself from outside the tree: the
   release notes, the marketplace entry, the pinned links, and the homepage
   (<https://atlasorchestrator.online/>) — which states its own version and skill count and can
   drift exactly as the About did.

9. **`make validate-manifest`.** It is deliberately NOT in `make ci`: it needs the `claude` binary,
   and `ci` must stay runnable with nothing but python3 and git. It is also the only check that
   validates the two manifests against **Claude Code's own schema** rather than this repo's idea of
   it — `check-plugin-manifest` never did, so an unrecognised field would have shipped silently.
   `--strict` fails on fields the runtime would merely ignore.

10. **`make check-release`.** It contains `check-release-discipline` and adds the host
    evidence gate, reading every input from the commit: every host
    `references/host-support.json` marks supported that needs live proof (Antigravity)
    must have its evidence record committed and bound to the release candidate —
    strict validation, preflight, the live installer test and a full native run on the
    same commit. `make ci` judges the same evidence on every release candidate (a
    `vX.Y.Z` tag, a version that differs from the newest reachable tag, or a host newly
    marked supported since that tag), so step 5
    already ran it. `.githooks/pre-push` runs it before publishing a release tag at
    `HEAD` or a version-bumping `main`, but the hook is **opt-in** and the remote CI
    lane runs **after** publication: the guarantee is the local hook plus this policy,
    not a server-side block. The remote lane sees a tag-only release candidate only if
    the tag reaches the remote no later than `main`; push them together, as step 5 does.

## What the gates do and do not prove

| Gate | Proves | Does **not** prove |
| --- | --- | --- |
| `check-release` (host evidence half) | every supported host that needs live proof has a well-formed, all-PASS record bound to `HEAD` and its bundle digest | that the record is honest — it is written by the operator from the kit's summary |
| `check-release-discipline` | the **preceding** version is tagged locally | the tag was pushed; that it points at the right commit |
| `test_release_tag_exists` | the **current** version's tag resolves and its manifest agrees | the tag was pushed; that a Release was published |
| `test_version_consistency` | the six version sites agree with each other | that the version they name exists anywhere |

That last row is the lesson worth keeping: **consistency is not existence.** For
fifteen versions those six sites agreed perfectly while every one of them pointed
at nothing.

## How v4.1.0 was pushed over a red tree

On 2026-09-12, hours after this document was written, its author pushed a tag over
a failing suite. The rule above was not forgotten. It was **dissolved by a shell
pipeline**:

```bash
make ci 2>&1 | grep -E "^(Ran|FAILED)" ; git push origin main vX
```

Two independent failures on one line:

1. **The pipe destroys the verdict.** A pipeline exits with its *last* command's
   status, so this construction reports `grep`'s result, not `make ci`'s. Even
   `&& git push` would have pushed. Filtering CI output is not a formatting
   choice; it is discarding the only thing CI produces.
2. **The `;` runs the push unconditionally.** It does not read anything.

A third failure made both survivable: `make ci` was at that moment *permanently*
red on this host for an unrelated, unfixable-looking reason
(`test_at_least_one_discovered_shell_rejects_pipefail` — no shell on a 2026 Linux
still rejects `set -o pipefail`). When red is the normal state, nobody reads red.
**A gate whose usual answer is "no" has already stopped being a gate.**

Three things changed, in the order that made each possible:

| Change | What it fixes |
| --- | --- |
| `tests/test_init_env_hook.py` gained an environment-independent static floor, and its behavioural half now finds `posh` | `make ci` can be green on a developer host, so red means something again |
| `.githooks/pre-push` refuses a push that `make ci` rejects | the rule stops depending on how a human types a command line |
| Step 5 above spells out "alone, in its own command" | the shorthand is named as the hazard it is |

The hook is **opt-in** (`make install-hooks`) and stays opt-in, for the reason the
row above states: a blocking gate is only safe to install once it can pass. It was
not worth writing while it could not.

**The tag was not moved.** `v4.1.0` points where it pointed. Rewriting a published
ref to tidy the record is the class this project corrects, not commits — the same
reason the fifteen untagged versions below stay untagged. The correction ships
forward, as a release, which is what a correction is supposed to look like here.

## Not backfilled

The fifteen untagged versions stay untagged. A tag asserts *"this commit is that
release"*, and manufacturing fifteen today to tidy a page would be a retroactive
claim about history — the class this project corrects, not commits. The gate is
forward-looking for the same reason.
