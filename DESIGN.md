# Design: Customer Intelligence

The locked system (D68, D72). Every new screen and every Hallmark run reads this first, and
screens share it. Change it on purpose; this file is the rule.

## System
- Genre: modern-minimal, app screens only (no marketing pages, no hero).
- Shell: left sidebar (collapses to icons, a drawer below 900px) and a 56px top bar.
- Look: white first, charcoal type, grey hairlines, one restrained blue for the main action.

## Tokens
`app/static/app.css` `:root` is the source of truth. No colour, font or radius is written
anywhere else: not in rules, not in inline styles, not in scripts. The roles:
- Surfaces: `--bg`, `--surface` (white), `--hover`, `--selected`; lines `--border`,
  `--border-subtle`, `--border-strong` (hover).
- Text: `--ink` (primary), `--ink-2` (secondary), `--ink-3` (muted, still read),
  `--ink-4` (placeholders and disabled only); `--on-ink` on any filled background.
- Accent: `--accent`, `--accent-hover`, `--accent-press`, `--accent-ink` (blue text on a tint),
  `--focus` (solid focus outline), `--ring` / `--ring-soft` (input glow).
- Status: `--success` `--warning` `--error` for dots, bars and icons; text uses the `-ink`
  shades (`--green`, `--orange`, `--red`) and the `-strong` / `-edge` pairs on notices.
- Type: Geist (`--font`), Geist Mono for codes and IDs only; 14px body, 12.5px labels.
- Space: 4px steps, `--s1` (4) to `--s10` (40). Paddings, margins and gaps stay on the scale.
- Shape: `--radius` 10px; pills fully round; 1px borders; no shadow on cards, one soft
  shadow (`--shadow-overlay`) on menus, dialogs and the palette.

## Controls
- Primary: `.btn` (blue fill), one per screen. Dialogs count as their own screen.
- Secondary: `.btn.secondary` (white, border) and `.btn.quiet`; danger `.btn.danger`.
- Heights: 36px controls, 30px compact, 44px rows and touch targets.
- Disabled: neutral fill, muted text, not-allowed cursor. Busy (working) looks different.
- Focus: a visible, solid `--focus` outline (3:1 or more) on every interactive element.

## Content
- Facts on one line are set apart by `<span class="sep">, </span>` (a hairline), never " · ".
- No label lines over headings; small labels only where they name a field.
- No "–" for a missing value: say "None", "Not given" or "Not scored". Ranges read "1 to 50".
- Money in ₹ with Indian grouping (`inr`); times in India time (`local`, `ui.when`).
- Never an invented number. A figure on screen comes from the database.

## Motion
- Still. Colour and background changes take 150ms; nothing animates width, height, top,
  left or margin; no entrance animations on page load. Reduced motion ends everything at once.

## States
Every region that loads data draws its empty state (what belongs here and the one action
that fills it) and keeps filters, tabs and pages in the URL. Destructive actions confirm or
undo.

## Exports
The tokens in `app/static/app.css` (app) and `app/templates/report_base.html` (PDF palette).
