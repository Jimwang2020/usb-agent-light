# ADR-001 · Publish as a fresh independent repository

Date: 2026-12-30

## Status

Accepted

## Context

The hardware driver, event aggregation, quiet-hours logic, hooks, and tests had already been validated in a private local project. That project's documentation and history also contained machine-specific paths, internal service names, operational notes, and information irrelevant to public users.

Publishing the old history would require auditing every historical commit and would permanently expose information even after deleting it from the latest files. Keeping the public code coupled to a desktop application would also make the hardware tool harder to reuse.

## Decision

Create `usb-agent-light` as a new repository with fresh public history. Reuse the mature standard-library implementation and tests, rename the package and user-facing configuration, remove machine-specific paths, and document only public hardware and behavior contracts.

License the project under MIT. Keep the existing private project and running production setup unchanged.

## Alternatives considered

- **Make the old repository public:** less initial work, but requires full history auditing and exposes irrelevant internal context. Rejected.
- **Publish only a protocol snippet:** easiest to maintain, but loses safe discovery, echo validation, state isolation, and the tested Claude Code integration. Rejected.
- **Apache-2.0:** provides an express patent grant, but adds complexity not needed by this small first release. MIT was selected for simplicity and broad reuse.

## Consequences

- Public users can clone and run one focused project without private infrastructure.
- Bug fixes that belong to the generic tool may need deliberate synchronization with other local consumers.
- Hardware compatibility claims remain narrow until other users provide reproducible tests.
- The public project begins at version `0.1.0`; its version does not inherit the private project's release numbering.
