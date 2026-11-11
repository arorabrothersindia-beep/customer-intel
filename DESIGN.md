# Design: Culet

The locked system (D68, D72; platinum and sapphire since D93). Every new screen and every Hallmark run reads this first, and
screens share it. Change it on purpose; this file is the rule.

## System
- Genre: modern-minimal, app screens only (no marketing pages, no hero).
- Shell: left sidebar (collapses to icons, a drawer below 900px) and a 56px top bar.
- Look: platinum and sapphire. White panels rest on a cool platinum canvas (the sidebar and
  top bar sit on the canvas too), navy ink, cool hairlines, one sapphire for the main action.
- Signature: the fit score is a cut stone (`ui.gem`): an octagon with a darker girdle and a
  lighter table, sapphire for 70 and up, platinum for 40 to 69, pale below. The one bold
  element; everything around it stays quiet.
- Jewel accents (D94): six gemstones carry meaning, never decoration. Sections: Dashboard and
  Review sapphire, Call queue and Products emerald, Ask Culet amethyst, Lists topaz, Customers
  aqua, Reports ruby (sidebar icons and the matching dashboard figure tiles). Trade topics a
  customer sells: Lab-grown emerald, Natural diamonds sapphire, Loose diamonds aqua, Bridal
  ruby, Fine jewellery amethyst, Watches topaz (`TRADE_TONES`, the `jewel` filter); how they
  sell (Wholesale, Retail, Trade terms) stays plain. Status keeps green, amber and red.
- Sign-in (D97): the sapphire band on the left holds the turning stone, lit from behind, the
  wordmark and the one line; the form sits on white on the right. On a phone the band is a short
  strip above the form.
- The sapphire band (D96): the dashboard's header and five key figures sit on deep sapphire
  (navy into sapphire, faint facet lines, today's date above the title); the figures are frosted
  glass with a hairline in their gemstone on top, the main action turns white. It and the sign-in
  panel are the only dark surfaces in the app: no other page gets a band. Below it, section headings carry a small tile in
  their gemstone and chart bars run from a lit top to a deep base.

## Tokens
`app/static/app.css` `:root` is the source of truth. No colour, font or radius is written
anywhere else: not in rules, not in inline styles, not in scripts. The roles:
- Surfaces: `--bg` (platinum canvas), `--surface` (white panels), `--hover`, `--selected`,
  `--hover-canvas` (hover on the canvas); lines `--border`,
  `--border-subtle`, `--border-strong` (hover); a field's edge is `--field-edge` (3:1 or more on
  white and on the canvas, D97), `--field-edge-hover` on hover.
- Text: `--ink` (primary), `--ink-2` (secondary), `--ink-3` (muted, still read),
  `--ink-4` (placeholders and disabled only); `--on-ink` on any filled background.
- Accent: `--accent`, `--accent-hover`, `--accent-press`, `--accent-ink` (blue text on a tint),
  `--focus` (solid focus outline), `--ring` / `--ring-soft` (input glow).
- Status: `--success` `--warning` `--error` for dots, bars and icons; text uses the `-ink`
  shades (`--green`, `--orange`, `--red`) and the `-strong` / `-edge` pairs on notices.
- Type: Geist (`--font`), Geist Mono for codes and IDs only. One scale, ratio 1.125 from the 14px
  body (D97): `--text-2xs` 11 (counts, keys), `-xs` 12.5 (labels, notes), `-sm` 14 (body), `-md`
  16, `-lg` 18, `-xl` 20, `-2xl` 22, `-3xl` 25, `-4xl` 28, `-5xl` 32, `-6xl` 36. No size between
  steps and no px size outside the tokens. Three weights: 400, 500, 600 (bold and heads are 600).
- Names typed in capitals show in title case on screen (`name_case`): "77 DIAMONDS LTD" reads
  "77 Diamonds Ltd"; DBA, LLC, US and initials such as DDC stay. Stored names, search, exports
  and the file's own value on Review keep the name exactly as given.
- Space: 4px steps, `--s1` (4) to `--s10` (40). Paddings, margins and gaps stay on the scale.
- Shape: `--radius` 8px for controls, `--radius-panel` 12px for panels, tables, lists and stat
  cards; pills fully round; 1px borders; panels carry the faint `--shadow-card` that sets them
  on the canvas, menus, dialogs and the palette `--shadow-overlay`.
- Gems: `--gem-{hi,mid,lo}` (table), `-edge` (girdle) and `-ink` (the number).
- Jewels: `--{sapphire,emerald,amethyst,aqua,ruby,topaz}` (icons), `-tint` (tiles, chips) and
  `-ink` (text on the tint); a `.tone-<gem>` class sets `--tone`, `--tone-tint`, `--tone-ink`.
- Band: `--hero-bg`, `--hero-shadow`, `--hero-facet`; text `--on-hero` / `-2` / `-3`, `--on-hero-up`;
  glass `--hero-glass`, `--hero-glass-hover`, lines `--hero-line`, `--hero-line-strong`.
- Charts: bars are solid (`--accent`, `--success`); a series over time is a 2px line with a fade
  under it (`--chart-fade-top` to `--chart-fade-base`) and one marker at its peak; gridlines solid.
  Progress `--progress-ready`, `--progress-review`.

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
- Still, with three deliberate exceptions for depth (D95). Colour and background changes take
  150ms; nothing animates width, height, top, left or margin; no entrance animations on page
  load. Reduced motion ends everything at once.
- The exceptions: the signature stone (`ui.stone`, a CSS 3D brilliant cut) turns once every
  16 s on the sign-in page only; figure cards (`.kpi`, `.stat`) tilt up to 3.5° toward the
  mouse and lift, with a soft light under the pointer; a fit gem turns once and a glint crosses
  it when its row is hovered. Mouse only. Tables, lists and reading panels never move.

## States
Every region that loads data draws its empty state (what belongs here and the one action
that fills it) and keeps filters, tabs and pages in the URL. Destructive actions confirm or
undo.

## Exports
The tokens in `app/static/app.css` (app) and `app/templates/report_base.html` (PDF palette).
The PDF follows the app on white paper: navy ink, cool hairlines, sapphire links and citations,
a sapphire rule under the header, emerald product tags; verified, inferred and stale keep
green, amber and red.
