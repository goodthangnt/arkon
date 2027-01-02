# Blue on white

## North Star
A calm, bright workspace. White surfaces on a cool grey page, dark blue for everything that can be clicked, and generous whitespace. The values live in `frontend/src/app/globals.css`; token names such as `sahara` are older than these colors.

## Colors
- **Primary (`#165d9a`):** buttons, links, focus and the active entry.
- **Background (`#f5f8fb`), surfaces (`#ffffff`):** cool grey page, white cards, sidebar and menus.
- **Text (`#1b2a38`), secondary text (`#4a5b6b`):** never with reduced opacity, which falls below 4.5:1.
- **Accent (`#e3f0f8`):** light tint behind the active entry, with `#124c7e` for its text.
- **Light blue (`#1f97c3`), yellow (`#fbe400`), red (`#ea2627`):** graphics and the thin line at the top of the sidebar and the sign-in card. They never carry text.
- **Error (`#b91c1c`):** error texts and destructive actions.
- **Wiki status:** seed `#64748b`, developing `#b45309`, mature `#0e7490`, evergreen `#15803d`; the same in the badge, the page tree and the graph.

## Typography
- **Headings:** Be Vietnam Pro, weight 600.
- **Text and labels:** Manrope.

## Elevation
- Soft shadow: `0 2px 16px rgba(27, 42, 56, 0.06)`.
- Separators `#d5dee7`; edges of input fields `#7b8ea0`, because a field must be recognizable (3:1).

## Components
- **Buttons:** solid primary fill, 8px radius. Destructive: red text on a pale red tint.
- **Cards:** white, thin border, generous padding.
- **Inputs:** white, visible edge, full-strength blue focus ring.

## Rules
- Text needs a contrast of 4.5:1, icons and edges of controls 3:1.
- Never show a state by color alone; add weight, fill or a label.
- The logo and name of an organization come from its settings, never from this repository. See `docs/SETUP.md`.
