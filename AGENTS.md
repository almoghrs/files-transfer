# Repository Guidelines

## Project Overview
This project is intended to upload files to GitHub so they can be transferred to another PC. The checkout currently has no application implementation, so this describes the goal rather than verified behavior.

## Architecture & Data Flow
No implementation or established architecture exists yet. The intended high-level flow is: select a file on one PC → upload it through GitHub → retrieve it on another PC. Do not assume a GitHub API, storage model, or authentication approach until code establishes it; update this section as the design becomes concrete.

## Key Directories
No source, test, configuration, or scripts directories are established yet. Add directory guidance here when those areas are introduced.

## Development Commands
No build, run, lint, or other development commands are defined yet. Document commands from the chosen project tooling once it exists; do not guess them.

## Code Conventions & Common Patterns
No language or code conventions are established. Follow the formatter and patterns adopted by the implementation, and record only non-obvious conventions that help contributors make consistent changes.

## Important Files
- `AGENTS.md` — repository-specific guidance for coding assistants.
- No application entry point or project/tooling manifest exists yet.

## Runtime/Tooling Preferences
The runtime, package manager, and toolchain have not been selected. Do not assume Node, Bun, or another runtime before project files establish the choice.

## Testing & QA
No test framework, test files, or QA commands are established yet. Once upload/retrieval behavior is implemented, add focused tests for that behavior and document the actual test command here.
