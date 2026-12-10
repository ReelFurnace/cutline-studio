# Projection Room · ReelFurnace design contract v1

ReelFurnace is a workspace for making narrated, full-motion Shorts. Visitors should understand what they can make; editors should know which Short they're changing, where their money goes, and what is safe to do next. Don't trade that clarity for a more theatrical interface.

**The visual idea:** a warm, printed film program outside; a graphite editing desk inside. The public signature is an illustrated, perforated film frame, not a pretend screenshot of a successful run. Use a single deliberate composition, like the lunar contact print on the homepage. The enamel furnace remains the character. It isn't a menu or a source of status information.

## Choose a mode, not another theme

Set one `data-rf-mode` on the document element. Load `/controls.css` once, after route-specific styles. This already-available shared asset keeps public and private sign-in styled without changing the server’s startup-evidence or access-control boundaries. The React inspector inherits its hosting document's tokens. No remote fonts, trackers, illustration services, extra client library or external stylesheet is required.

| Mode | Actual pages | Page and interaction pattern |
| --- | --- | --- |
| public | Home `/` | One promise, original illustration and a primary entry point. Illustrative frames must be identified as such. Retain public/private entry variations, motion controls and the working back-to-top link. |
| access | Public sign-in/sign-up, private sign-in, onboarding | Put the sign-in or current setup step first on narrow screens. One visible primary action. Distinguish required setup from the optional provider key. Never add fake sign-in, a required payment or native alerts. |
| operate | Create, Runs, individual run | Composer with a short guide; a scan-friendly runs list; one timeline for the selected Short. Name the current step. An ambiguous provider response is not a rejection. Preserve every existing cost/confirmation gate. |
| operate | Library, Publishing, Settings (including workspaces) | Library is the shelf for finished cuts. Keep preview, approval and download distinct. Distinguish manual export from YouTube connection; never imply an upload succeeded. Group preference, scope and credential controls separately. |
| operate | Director, Review, React Plan Inspector | Lead with subject and status, then story/technical evidence. The Inspector is **read only**; its selection is navigation, not an edit or receipt check. Old write/recovery UI stays on its existing routes. |
| read | Privacy, YouTube connection terms | Single readable text column. Real headings and lists, underlined references, no CTA competing with the text. Keep anchors like `#youtube` intact. |

## Tokens and composition

Canonical definitions: [web/controls.css](web/controls.css). In new code reference the semantic token, not a hexadecimal equivalent. In older CSS, `--ink` means different things on different pages; **never use it for new work**. `--rf-ink` always means readable foreground.

| Role | Token(s) | Use |
| --- | --- | --- |
| Planes | `--rf-canvas`, `--rf-surface`, `--rf-raised`, `--rf-field` | Page, grouped task, active/raised area, entry/well. Use spacing or a hairline before adding a card. |
| Reading | `--rf-ink`, `--rf-muted` | Primary and secondary **readable** text. Disabled, placeholder, warning and secondary text are different roles. |
| Boundaries | `--rf-line`, `--rf-edge`, `--rf-focus` | Decorative divider, essential control boundary, keyboard ring. A quiet hairline alone cannot identify a control. |
| Actions | `--rf-ember`, `--rf-on-ember` | Primary action or link. Use the pair for filled buttons; do not assume dark or white text works in both modes. |
| Outcomes | `--rf-success`, `--rf-warning`, `--rf-danger` | Confirmed, attention/unknown, failed. Supply a plain-language label; color is supplementary. |
| Artwork | `--rf-paper`, `--rf-charcoal`, `--rf-print`, `--rf-lamp` | Illustrations or the contrasting editorial sheet. Not replacements for adaptive interface tokens. |
| Type | `--rf-display`, `--rf-sans`, `--rf-mono` | Serif for the main editorial heading; sans for work, controls and body; mono for actual timecodes, IDs or technical data. Never make whole paragraphs uppercase or mono. |
| Geometry | `--rf-s1`…`--rf-s8`, `--rf-radius`, `--rf-target`, `--rf-measure` | 4, 8, 12, 16, 24, 32, 48, 64 px at default type size; modest radius; 44 px preferred touch target; roughly 65 characters per reading line. |
| Motion | `--rf-fast`, `--rf-ease` | Short state transitions. Motion shouldn't be required to learn the result. |

Use one page title. Express worksheet structure with headings, alignment and rules rather than a grid of identical cards. Keep the boldest visual weight on the current task, not a decorative label. Tables, collection rows and timecodes should scan along a consistent vertical edge. Put real information before decorative art at narrow widths. Use local artwork and system fallbacks; never ship an external font just to match a mockup.

## Components and states

- **Navigation:** current destination has text, `aria-current="page"` and a visible non-color cue. The sticky mast has a solid fallback. Desktop rail can collapse from the bottom. On small screens its narrow rail remains and the expanded nav overlays from the left; don't shift the content, add a hamburger or trap background focus as if it were a modal. Account/workspace identity must wrap or remain discoverable.
- **Forms:** visible labels, descriptions for limits and requirements; placeholders aren't labels. Pair inline validation with accessible error text. Keep keyboard/arrow navigation and focus return when enhancing a native select. Distinguish normal, focused, pending, disabled and invalid. A disabled operation should tell the editor what would enable it. Use numbers with units.
- **Busy / empty:** keep unrelated controls and navigation usable. Announce a meaningful loading label, not an endless spinner. “No finished Shorts in this workspace” is different from a network error. Don't offer a paid action as the default answer to an unknown outcome.
- **Results / dialogs:** reserve polite status for updates, alerts for errors that need attention. For destructive or paid actions retain the existing deliberate confirmation and accurate cost language. Escape, cancel and focus return are required for dialogs. Don't replace persistent error recovery with a disappearing toast.
- **Evidence:** label drafts, planned timing, measured timing, estimated exposure and confirmed results accurately. Show truncation or uncertainty explicitly. Label read-only views; no implied editing, saving or retry from a styling change. A read-only check must never queue work.
- **Artwork and motion:** the hero image is a frame study, not generated proof. Decorative SVG/canvas is hidden from screen readers when a caption supplies its meaning. Respect the mascot toggle, separate hero pause, reduced motion, offscreen and background tab behavior. No essential text inside an image. Don't borrow film imagery from unverified sources.

## Before opening a UI pull request

1. Name the mode, route(s), actual task and scope. Check rendered WSGI **public, private and signed-in synthetic** variants, not just raw template files. Do not edit markup used by server-side auth substitutions without an actual response test.
2. Test phone widths **320 and 390**, the navigation boundary **719, 720 and 721**, tablet **768** and desktop **1440**. Check long labels and wrapped actions at high zoom, no page-level horizontal scrolling, content and focus not hidden behind fixed controls; a long code block may scroll internally.
3. Tab from the skip link through primary actions; test Shift+Tab, Enter/Space and Escape where applicable. Check menu open/close, restored focus, selected state, disabled/loading feedback, active-link labels and status announcements. Test with reduced motion; keep forced-color focus visible.
4. Check default, empty, long content, loading, error/unknown and success in each affected interaction. Use fake workspaces, fake receipts and local responses. No real account, OAuth grant, saved customer data or paid provider call is a visual fixture.
5. Run `python -m unittest discover -s tests -p 'test_design_system.py' -v`. For Inspector changes also run the locked typecheck, component suite and Vite build in [frontend/README.md](frontend/README.md). For landing changes, run the optional real-click check with Python Playwright and an existing Chromium: `python tools/design_home_browser.py --chromium /path/to/chromium`. It exercises animation controls, the mascot and keyboard focus after returning to the top without opening a network listener. Inspect representative desktop/phone screenshots alongside the prior rendering. Record **what ran and what didn't** in the PR. Passing token-contrast tests does not establish rendered contrast, focus behavior or WCAG conformance.
6. Link the PR and unverified routes/states to [the design tracker](https://github.com/ReelFurnace/cutline-studio/issues/179) and migration slices to [#145](https://github.com/ReelFurnace/cutline-studio/issues/145). A rules file or shared sheet alone is not whole-site visual acceptance.

## Source decisions

The guidance below informed the design, not the application's runtime or a global agent installation. No vendor stylesheet, package or prompt is vendored.

- [Hallmark · pinned guidance](https://github.com/Nutlope/hallmark/blob/04977e15f3dfd6ee4b74c887dac3eb52665d6c92/skills/hallmark/SKILL.md): a recognizable, product-specific concept; here it is an original frame study rather than generic promotional cards.
- [Impeccable · pinned guidance](https://github.com/pbakaus/impeccable/blob/bdcf4f19e48b45810a6bb35629e4a38fb61783ec/.agents/skills/impeccable/SKILL.md): use task hierarchy, useful labels and calibrated density; simplify redundant eyebrows before adding visual polish.
- [Taste Skill · pinned guidance](https://github.com/Leonxlnx/taste-skill/blob/952435f63acece7d2fcb4b4d3c1786c1c43603e0/skills/taste-skill/SKILL.md): make deliberate compositional choices and verify them in a browser. Strong public art direction does **not** justify gratuitous dashboard motion, remote images, global installation or a second frontend framework.
