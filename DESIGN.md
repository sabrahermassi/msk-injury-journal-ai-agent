---
name: MSK Injury Journal
description: A calm, sage and forest-green journal for injury records.
colors:
  bg: "#f2f5f2"
  card: "#ffffff"
  raised: "#ffffff"
  text: "#142922"
  muted: "#69706a"
  border: "#e0e7e1"
  input: "#d3d8d4"
  accent: "#21382b"
  on-accent: "#f4f7f1"
  sage: "#e2ece4"
  sage-text: "#3b5c4a"
  chart: "#7a8f72"
  error: "#a5453f"
  success: "#3b7a4a"
  pain-low-bg: "#dcefe0"
  pain-low: "#24593a"
  pain-mid-bg: "#f7ead0"
  pain-mid: "#7a5200"
  pain-mid-dot: "#b7801a"
  pain-high-bg: "#f6ded8"
  pain-high: "#93352c"
  mark: "#f2dd8f"
  on-mark: "#142922"
typography:
  display:
    fontFamily: "Newsreader, ui-serif, Georgia, serif"
    fontSize: "2.125rem"
    fontWeight: 500
    lineHeight: 1.1
    letterSpacing: "-0.015em"
  section:
    fontFamily: "Newsreader, ui-serif, Georgia, serif"
    fontSize: "1.625rem"
  card:
    fontFamily: "Newsreader, ui-serif, Georgia, serif"
    fontSize: "1.25rem"
    fontWeight: 600
  read:
    fontFamily: "Figtree, ui-sans-serif, system-ui, sans-serif"
    fontSize: "1.0625rem"
    lineHeight: 1.65
  body:
    fontFamily: "Figtree, ui-sans-serif, system-ui, sans-serif"
    fontSize: "1rem"
    lineHeight: 1.6
  secondary:
    fontFamily: "Figtree, ui-sans-serif, system-ui, sans-serif"
    fontSize: "0.875rem"
  small:
    fontFamily: "Figtree, ui-sans-serif, system-ui, sans-serif"
    fontSize: "0.8125rem"
rounded:
  tag: "6px"
  control: "8px"
  card: "12px"
components:
  button-primary:
    backgroundColor: "{colors.accent}"
    textColor: "{colors.on-accent}"
    rounded: "{rounded.control}"
    padding: "0 18px"
    height: "40px"
  button-secondary:
    backgroundColor: "{colors.raised}"
    textColor: "{colors.text}"
    rounded: "{rounded.control}"
  button-secondary-hover:
    backgroundColor: "{colors.sage}"
  field:
    backgroundColor: "{colors.raised}"
    rounded: "{rounded.control}"
    padding: "9px 12px"
  card:
    backgroundColor: "{colors.card}"
    rounded: "{rounded.card}"
    padding: "20px 22px"
  tag:
    backgroundColor: "{colors.sage}"
    textColor: "{colors.sage-text}"
    rounded: "{rounded.tag}"
    padding: "4px 10px"
---

# Design System: MSK Injury Journal

## Overview

**Creative North Star: "The Recovery Notebook"**

A quiet notebook for injuries: a soft sage page, white cards, dark forest green for the one thing to press, and serif headings. It is a tool first, so reading and finding beat decoration. Light theme only.

**Key Characteristics:**
- Calm, roomy, one main button per task
- Colour carries meaning: pain level, helped, did not help
- Flat surfaces with hairline borders
- Leaf art and the italic warm line are the only ornament

## Colors

Muted greens on a pale sage page, with colour kept for meaning.

- **Forest** (`accent`): the main button, focus outlines and strong text marks.
- **Sage** (`sage`, `sage-text`): the current page in the menu, tags and soft hover.
- **Mist and white** (`bg`, `card`, `raised`): the page, then cards and fields.
- **Ink and grey** (`text`, `muted`, `border`, `input`): text, hints, hairlines and field outlines.
- **Pain levels** (`pain-low`, `pain-mid`, `pain-high` and their backgrounds): pain level tags and chart dots.
- **State** (`error`, `success`, `mark`): failures, what worked and a highlighted quote.

**The Pain Colour Rule.** Green is pain 1 to 3, amber 4 to 6, red 7 to 10. Always show the number too.

## Typography

Newsreader serif for headings, Figtree for everything read or pressed. The sizes are in the variables above.

**The Warm Line Rule.** Crimson Text italic is for encouraging lines only, never for forms or instructions.

## Layout

- A 256px sidebar beside the page; the page is at most 1200px wide.
- A main column with a 365px side column, which drops below at 1100px.
- Log in, the invite and the new password are two equal halves: what the app does on sage with the leaf art, then the form in a card. The left half's pieces rise one after another; the form is there at once. At 760px only the form shows.
- Ask fills the window after the first question: the chat, what is being read (only when there is something; its × closes it until you press a source) and a 360px agent history, each scrolling on its own.
- At 760px the sidebar becomes a menu and rows stack.
- Spacing is 8, 12, 16 or 24px: 8 inside a pair, 16 between boxes, 24 around a panel's edge and between sections.
- The page's own padding is `--page-top`, `--page-side` and `--page-bottom`, smaller on a phone.
- A field or drop-down is 44px high, with a small label above it, never inside it, and the same outline everywhere.
- An open drop-down list is the app's own: a card with a soft shadow, the chosen row on `--sage` with a tick, a lighter one under the pointer. A browser without customizable selects shows its own list.
- A pain level is always the slider, and its far left means none. Buttons in a form are 44px, the main one first.
- The Search and Ask boxes are soft: rounded 20px, a pale edge, a light shadow, and an arrow that stays pale until there is something to send.
- Outlines are pale by the owner's choice, below WCAG 2.2's 3:1 for a field's edge. A field being typed in darkens its edge; buttons keep a ring for the keyboard.
- Every area that scrolls has the same thin bar, and a column at its end does not move the page. The browser's own bounce stays. Every page opens at its top.
- Boxes in a row are equal columns, and a slider is one column wide.
- The main search box is the one exception to the height: 60px, so it stands above its filters.

## Elevation & Depth

**The Flat Rule.** No drop shadows, except a soft one under the Search and Ask boxes and an open drop-down list. Depth comes from a white card on the sage page and a hairline border.

## Shapes

Gently rounded: 12px cards and lists, 8px buttons and fields, 6px tags.

## Components

- **Buttons:** solid forest for the one main action of a task, white with an outline for the others; they shrink slightly when pressed.
- **Button size:** main and other buttons are the same size and shape: 40px high (`--height-button`), 44px on a phone (`--height-tap`). Only colour sets them apart.
- **Switch:** choosing between two views is not a button; the pale sage flows to the chosen side.
- **Delete:** red outline, and it asks first.
- **Fields:** white, outlined, 8px corners.
- **Cards:** white, hairline border, 12px corners, no shadow.
- **Tags:** small and soft; pain level tags use the pain colours.
- **Menu:** the current page has a sage background and bold text.
- **Motion:** pages and opened parts rise into place, and the room for what opens in place grows and shrinks (`Fold.tsx`), in one slide: its content is there before it opens and only fades; hover colours ease in.

## Do's and Don'ts

### Do:
- Do take every colour, size and radius from the variables in web/src/index.css.
- Do keep text at 13px or larger and touch targets at 44px on a phone.
- Do meet WCAG 2.2 AA, except the pale field and button outlines the owner chose, and keep the focus ring on buttons.
- Do respect reduced motion.

### Don't:
- Don't write a new colour or size into a component.
- Don't use a coloured stripe on the side of a card.
- Don't add a second solid green button to one task.
- Don't show a control with nothing behind it.
