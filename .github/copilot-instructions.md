# Periscool project guidance

- Consult docs/architecture.md before changing application boundaries,
  persistence, student forms, or deployment.
- The architecture document describes the target design; inspect the
  implementation before assuming a component exists.
- Keep business rules in application services rather than duplicating
  them across parent and administrator interfaces.