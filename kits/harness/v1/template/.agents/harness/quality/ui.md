# UI quality

Use for interface design, implementation, review and product wording. Judge the interface by the
user's task and the project's visual direction, not by whether it matches a fashionable template.

## Establish the direction

Inspect the existing product, design system, components, assets and relevant reference screens.
Identify the intended user, primary action, information density and constraints. For an established
interface, extend its visual language unless the requested change calls for a new direction.
For a new interface, choose a coherent direction grounded in the product and supplied references;
ask only when a missing preference would materially change the result.

Use purposeful hierarchy, typography, spacing, color and imagery. Avoid assembling unrelated
cards, decorative icons, large empty sections and generic promotional copy without a user need.
Gradients, rounded corners, shadows and particular colors are design choices, not universal bans.
Do not mistake removing those treatments for improving the interface.

## Design the whole interaction

- Make the main action and the relationship between information clear. Use realistic content
  lengths and representative data, including sparse and dense states. Mark illustrative data;
  do not invent real customer claims, metrics or product capabilities.
- Cover the relevant loading, empty, error, success, disabled and recovery states. Show what
  happened and what the user can do next. Keep labels and state terms consistent.
- Write short product messages in the user's vocabulary. Expose implementation details only
  when they help the user decide or recover; avoid internal workflow and verification chatter.
- Preserve semantic controls, accessible names, keyboard operation, visible focus and readable
  contrast. Check relevant viewport sizes, long text and overflow. Respect reduced-motion needs
  when animation is part of the change.
- Reuse project components and tokens. Treat visual consistency and interaction correctness as
  separate checks; a familiar component can still have the wrong behavior or state.

## Inspect the actual result

Use the project's available preview or application to inspect the changed interface at relevant
sizes and states. Exercise the main journey and meaningful recovery paths; check the action and
its resulting state, not only an attractive final screenshot. Inspect console or network failures
when they bear on that journey. Use comparison images or recordings when they clarify the change.

If the interface cannot be run or rendered, explain that limitation and the available evidence.
Do not label source inspection as visual verification. Evaluate hierarchy, readability, fit to
the product and usability with concrete observations; do not substitute a style keyword score.
Keep changes and evidence proportional to the affected surface and existing project checks.
