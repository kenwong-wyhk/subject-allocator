# Design: Subject Allocator (WYHK)

The locked system shared by the Teacher Workbench (`/`) and the Form 3 Student Portal (`/student` and standalone Firebase Hosting in `firebase/public/`). Every Hallmark run reads this first and both surfaces share it. Change it on purpose; the file is the rule.

## System
- Genre: editorial
- Shape of the first page: app screen (`--scope app`, `--redesign restyle`)
- Theme: brand · Wah Yan College, Hong Kong (`brand-spec.md`, 2026-12-05)
- Axes: light/roman-serif/cool-navy · posture: full-palette (WYHK navy field masthead, cool white paper canvas, crimson red seal hairline & priority signal, slate ink)

## Tokens
`static/css/tokens.css` (and the mirrored `:root` block inside self-contained `firebase/public/css/student.css`) are the source of truth. The roles:
```css
:root {
  --color-surface: oklch(99.2% 0.005 255);  --color-paper: oklch(98.2% 0.005 255);
  --color-paper-2: oklch(94.2% 0.012 252);  --color-paper-3: oklch(90.6% 0.017 250);
  --color-ink: oklch(26.5% 0.024 256);      --color-ink-2: oklch(40.0% 0.020 258);
  --color-muted: oklch(48.5% 0.020 255);    --color-rule: oklch(83.8% 0.017 251);
  --color-btn-border: oklch(71.5% 0.019 253);
  --color-field: oklch(31.4% 0.103 255);    --color-accent: oklch(31.4% 0.103 255);
  --color-accent-deep: oklch(25.2% 0.085 256); --color-accent-soft: oklch(88.2% 0.028 242);
  --color-accent-wash: oklch(94.6% 0.015 245); --color-accent-ink: oklch(98.6% 0.005 253);
  --color-accent-ink-2: oklch(90.8% 0.016 244);
  --color-seal: oklch(44.4% 0.171 28);      --color-seal-deep: oklch(33.7% 0.124 27);
  --color-seal-soft: oklch(94.6% 0.024 26); --color-seal-ink: oklch(98.6% 0.005 26);
  --color-focus: oklch(40.0% 0.130 255);    --color-focus-dark: oklch(93.5% 0.025 242);
  --color-error: oklch(44.4% 0.171 28);     --color-error-deep: oklch(33.7% 0.124 27);
  --color-error-soft: oklch(94.6% 0.024 26);
  --color-success: oklch(41.5% 0.098 155);  --color-success-soft: oklch(93.6% 0.026 155);
  --font-display: "Spectral", "Georgia", ui-serif, serif;
  --font-body: "Source Sans 3", "Source Sans Pro", ui-sans-serif, system-ui, sans-serif;
  --font-outlier: ui-monospace, "SFMono-Regular", Menlo, Consolas, monospace;
  --radius-card: 6px;  --radius-input: 4px;  --radius-pill: 999px;
  --rule-hair: 1px;    --rule-seal: 2px;     --shadow-card: none;
}
```
Three font weights total across both surfaces (`400`, `600`, `700`), `font-synthesis: none`, fixed app type scale (`1.2` ratio from `16px` body), `tabular-nums` on all ranks, counts, weights, capacities, scores, and countdown timers. The spacing scale (`--space-3xs` 2px to `--space-4xl` 144px), easings, and durations (`--dur-micro` 120ms, `--dur-short` 220ms, `--dur-long` 420ms) live in `tokens.css`.

## Controls
- Primary: WYHK Navy (`--color-accent`) fill with `--color-accent-ink` (`12.3:1` contrast) · `4px` radius · `36px` height (`44px` hit target via expansion / coarse pointers)
- Secondary: `1px` `--color-rule` outline on transparent/surface · same `4px` radius and `36px` height
- Destructive: `1px` `--color-seal` outline with `--color-seal-deep` ink (`--color-seal-soft` hover wash)
- Masthead: Full-width WYHK Navy (`--color-field`) top band with `2px` WYHK Crimson (`--color-seal`) bottom stripe; typographic wordmark only (no redrawn crest)
- Focus: Instant `2px` `--color-focus` outline (`--color-focus-dark` on dark navy masthead), inset `-3px` on inputs; zero focus fade

## Motion
- Character: brisk and quiet; state transitions only (`--dur-micro` and `--dur-short` on `transform`, `opacity`, colour, border-color); never `transition: all`; no load reveals; under `prefers-reduced-motion: reduce` all durations collapse immediately.

## Exports
- Teacher Workbench: `static/css/tokens.css` + `static/css/base.css` + `static/css/app.css`
- Form 3 Student Portal (standalone Firebase Hosting): mirrored `:root` block inside `firebase/public/css/student.css` (zero `/static/` links).
