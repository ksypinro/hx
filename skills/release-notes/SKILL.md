---
name: release-notes
description: Write release notes or a CHANGELOG entry for a version, from the commits and diffs since the last release. Use when asked for release notes, a changelog, or "what changed in vX".
---
# Release notes

1. Find the range: the last release tag (`git describe --tags --abbrev=0`)
   to HEAD. If there are no tags, ask which commit the last release was.
2. Read `git log --oneline <tag>..HEAD`, then the diffs of anything whose
   message does not say what changed for a user.
3. Group by what a user notices, not by file:
   - **Added** -- new behaviour a user can use.
   - **Changed** -- existing behaviour that now works differently.
   - **Fixed** -- bugs, each in one line: the symptom, not the cause.
   - **Removed** / **Deprecated** -- anything a user must act on. Put these
     first if they exist.
4. One line per item, present tense, no commit hashes, no internal names.
   Leave out refactors, test-only and CI-only changes.
5. If CHANGELOG.md exists, add the entry at the top in its existing format
   and date it; do not rewrite older entries.
