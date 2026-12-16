# Code quality

Use for implementation design, coding, debugging, refactoring, code review and code comments. Apply the project's
contracts and checks to the affected behavior; keep the change within its requested outcome.

## Shape the change

- Trace the affected callers, data and existing examples before choosing an implementation.
  Identify state ownership, input/output contracts and the conditions that must always hold.
- Prefer one source of truth and a supported path for each operation. Make invalid states hard
  to express through suitable types, APIs and module boundaries. Validate external inputs at
  their real boundaries; preserve necessary runtime, permission and persistence checks.
- Reuse the project's architecture. Choose a coherent small change over speculative layers,
  duplicated state or one-off wrappers. Investigate repeated workarounds at their source;
  unrelated cleanup and redesign remain separate work.
- For behavior involving retries or concurrency, inspect partial failure, duplicate operations
  and shared-state ownership. Do not assume a successful request proves the stored result.

## Comments preserve reasons

Remove commentary that only repeats clear code. Improve unclear names before explaining them.
Retain useful reasons, external constraints, tradeoffs and known limits that the code cannot show.
Tie a claim about performance, compatibility or intent to an observed fact or an actual decision;
do not invent a rationale after reading the implementation.

Enforce important conditions with types or behavioral checks where practical. A check may protect
a condition while a comment explains its reason. Before removing a comment that carries a domain
rule or contract, identify where its meaning is preserved or enforced. Do not use a comment to
justify an unverified delay, swallowed error or other workaround, and do not impose a comment quota.

## Turn recurring mistakes into prevention

When the same correction recurs, use retained evidence to identify the mistake class. Within the
authorized scope, prefer a structural fix, then types or a precise static check, then a behavior
test. Keep prose for decisions that still require judgment. A diagnostic should name the useful
alternative, not merely reject the code. Confirm that a new check catches the actual failure and
still accepts valid behavior. Preserve existing consumers when replacing a pattern.

## Verify observable behavior

- For a bug, reproduce the symptom or establish a focused failing check, trace its cause, then
  verify the corrected behavior through the same relevant path.
- Use existing tests and the real UI, CLI, API or artifact when that is needed to prove the
  requested result. Check meaningful failure states and side effects as well as a successful
  response. Mocks do not prove an integration they replace.
- Test user-observable contracts rather than copying implementation steps into assertions.
  Add or change tests when they protect meaningful behavior; avoid ritual tests for trivial edits.
- Keep command results tied to the actual changed revision. Passing compilation, a checklist,
  a self-report or another agent's agreement alone does not demonstrate the requested behavior.
  Distinguish reproduced defects from design concerns and unverified hypotheses during review.
- Report what changed, why, the checks actually run and material remaining limits. For measured
  improvements, identify the baseline and conditions; do not infer gains from smaller code alone.
