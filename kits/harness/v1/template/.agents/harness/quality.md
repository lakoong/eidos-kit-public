# Task quality

Select quality guidance by the requested outcome and affected surface, independently of the
single risk route. Read only the applicable profiles. Project domain rules, existing design and
document standards, and the user's requested result remain authoritative.
When the task expands, add only the newly relevant profiles. Reuse guidance already read in this
session unless its content or applicability has changed.

| Profile | Use for | Boundary |
| --- | --- | --- |
| [Code](quality/code.md) | Designing, implementing, debugging, refactoring or reviewing program behavior, tests and code comments | A technical explanation alone does not require the code workflow. |
| [UI](quality/ui.md) | Designing, implementing or reviewing visible interfaces, interactions and product wording | Follow the project's visual direction; no universal visual style is imposed. |
| [Writing](quality/writing.md) | Creating, revising or organizing documents; substantial explanations, analyses and result reports | Routine acknowledgments and brief progress updates need no document workflow. |

## Combine only what the task needs

- Backend behavior: code. UI implementation: code and UI. A UI wording or visual review: UI;
  add code when changing program behavior or implementation.
- Code with a README or design-document change: code and writing. Document-only work: writing.
- Code comments belong to code; short product messages belong to UI. A separate user guide or
  substantial explanation also uses writing.
- Pure explanations remain R0. Applying writing guidance does not create files, Work, claims or
  change checks. Document placement and edition handling apply only when working on artifacts.

## Use the existing workflow

Choose criteria that matter to the task and use the project's actual tools and evidence. These
profiles do not add a risk route, task tracker, approval, mandatory report or numeric quality score.
They do not authorize broader changes or replace domain requirements and canonical checks.
For changes, put relevant completion criteria and verification in the existing Work or project
execution record. Keep a small edit small; use independent review when its risk route requires it.

The kit supplies guidance, not an application driver, visual template or automatic writing grader.
Do not generate a new tool or impose formal verification merely to satisfy a profile. Reuse the
project's checks; propose a missing capability only when it addresses a concrete verification gap.
