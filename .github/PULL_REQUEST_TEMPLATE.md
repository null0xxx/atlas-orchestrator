## Summary

<!-- What changed, why, and what is the proof boundary (what your tests prove and what they do not prove)? -->

## Related issues

<!-- e.g. Fixes #123 / Refs #456 -->

## Checklist

- [ ] Staged files (`git add`) and ran `make ci` **standalone (unpiped)**, confirming exit status `0`
- [ ] Regenerated host bundles with `make host-bundles` if any template in `references/host-sources/`, profile in `references/host-profiles/`, or hook changed
- [ ] Added or updated stdlib `unittest` tests (`tests/test_<module>.py`) covering both happy paths and failure/refusal paths
- [ ] Made **no** direct hand-edits to generated host bundles (`dist/antigravity/`, rendered host skills/roles) or vendored upstream skills (`references/upstream-skills/`)
- [ ] If any new `.md` file was added: passes `make check-strict`, linked in `README.md` or `references/*.md` (`make inventory-drift`), and `AGENTS.md` tracked-doc count updated (`tests/test_tracked_docs_count.py`)
- [ ] Did **not** bump `version` unless cutting a release per `docs/release-policy.md`
- [ ] Reviewed remote CI results across all four lanes (`.github/workflows/check.yml`, `.github/workflows/native-floor.yml`, `.github/workflows/sast-floor.yml`, `.github/workflows/isolation-floor.yml`)
