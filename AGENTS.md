# Rules for this repository

- Use conventional commit messages (`feat:`, `fix:`, `docs:` ...); they drive releases.
- Never mention Claude, Claude Code or Anthropic in commits, pull requests, code or docs. Do not add
  `Co-Authored-By` lines or "Generated with" lines.
- Third-party actions are pinned to a full commit SHA and run on node24.
- Every dependency CI installs is pinned, indirect ones included: lock files (`package-lock.json`,
  pip-compile output with hashes, Gradle versions), never a bare `pip install <name>` or a `>=`
  range at install time. New releases arrive only through Dependabot, after its 7-day cooldown.
- Reporting stays read-only: report jobs read and comment, they never change the repository.
- CI comes from the shared workflows of shreyasajj/ci (`.github/workflows/ci.yml` calls them); change
  them there, not here.
