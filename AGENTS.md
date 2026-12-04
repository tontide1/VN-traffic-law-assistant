## Tooling

- **Python**: use `uv` for environments, dependencies, and command execution (`uv sync`, `uv add`, `uv run ...`). Do not use `pip`, `poetry`, or `conda` directly.
- **Frontend / JS / TS**: use `bun` for installs, scripts, tests, and one-off binaries (`bun install`, `bun run ...`, `bun test`, `bunx ...`). Do not use `npm`, `yarn`, or `pnpm` directly.

## Project docs

- `CONTEXT.md` — project orientation for agents: architecture, repo map, data, API/SSE contracts, invariants, commands.
- `ROADMAP.md` — phases and milestones toward completion.
- `TODO.md` — actionable checklist by phase.
- `HANDOFF.md` — end-of-session handoff; add a new entry each session.

## Agent skills

### Issue tracker

Issues and specs live as markdown files under `.scratch/<feature>/`. See `docs/agents/issue-tracker.md`.

### Triage labels

Five canonical triage roles, default label strings. See `docs/agents/triage-labels.md`.

### Domain docs

Single-context: one `GLOSSARY.md` plus `docs/adr/` at the repo root. See `docs/agents/domain.md`.
