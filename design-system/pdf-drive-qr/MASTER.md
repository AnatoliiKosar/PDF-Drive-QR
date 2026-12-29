# Design System Master File

> **LOGIC:** When building a specific page, first check `design-system/pages/[page-name].md`.
> If that file exists, its rules **override** this Master file.
> If not, strictly follow the rules below.

---

**Project:** PDF Drive QR
**Generated:** 2026-12-29 (via `ui-ux-pro-max`)
**Category:** Scanner & Document Manager
**Style:** Minimalism & Swiss Style — adapted for offline macOS desktop utility (`pywebview` WKWebView)
**Token files:** `tokens.json` (W3C DTCG JSON), `tokens.css` (`:root` + `[data-theme="dark"]` custom properties)
**Design Dials:** Variance 4/10 (Balanced / Modern) | Motion 4/10 (Standard) | Density 6/10 (Standard)

---

## Color Palette (WCAG AA >= 4.5:1 Verified)

### Light Mode (Default)
| Role | Hex | CSS Variable |
|------|-----|--------------|
| Primary | `#1E293B` | `--color-primary` |
| On Primary | `#FFFFFF` | `--color-on-primary` |
| Secondary | `#334155` | `--color-secondary` |
| Accent / Primary CTA | `#2563EB` | `--color-accent` |
| Accent Hover | `#1D4ED8` | `--color-accent-hover` |
| On Accent | `#FFFFFF` | `--color-on-accent` |
| Background | `#F8FAFC` | `--color-background` |
| Foreground (Ink) | `#0F172A` | `--color-foreground` |
| Card / Surface | `#FFFFFF` | `--color-card` |
| Muted Surface | `#F1F5F9` | `--color-muted` |
| Muted Foreground | `#475569` | `--color-muted-foreground` |
| Border | `#E2E8F0` | `--color-border` |
| Success | `#15803D` | `--color-success` |
| Warning | `#B45309` | `--color-warning` |
| Destructive | `#DC2626` | `--color-destructive` |
| Focus Ring | `#2563EB` | `--color-ring` |

### Dark Mode (`[data-theme="dark"]`)
| Role | Hex | CSS Variable |
|------|-----|--------------|
| Background | `#0B1120` | `--color-background` |
| Card / Surface | `#111827` | `--color-card` |
| Muted Surface | `#1E293B` | `--color-muted` |
| Foreground (Ink) | `#F8FAFC` | `--color-foreground` |
| Muted Foreground | `#94A3B8` | `--color-muted-foreground` |
| Border | `#26334D` | `--color-border` |
| Accent / CTA | `#3B82F6` | `--color-accent` |
| Accent Hover | `#2563EB` | `--color-accent-hover` |
| Success | `#4ADE80` | `--color-success` |
| Warning | `#FBBF24` | `--color-warning` |
| Destructive | `#F87171` | `--color-destructive` |
| Focus Ring | `#60A5FA` | `--color-ring` |

## Typography (100% Offline System Stack)
- **Heading & UI:** `-apple-system, BlinkMacSystemFont, "SF Pro Text", "Helvetica Neue", system-ui, sans-serif`
- **Monospace (URLs, paths, counters):** `"SF Mono", Menlo, Consolas, ui-monospace, monospace`
- **Type Scale:** `12px` (captions/badges), `13px` (secondary UI), `14px` (body base), `16px` (section headers), `18px` (window title / primary metric)
- **Tabular numbers:** `font-variant-numeric: tabular-nums` on progress percentages, file sizes, and counts.

## Spacing & Geometry
- 4px / 8px incremental spacing scale (`--space-xs: 4px` through `--space-2xl: 48px`)
- Consistent radii: `6px` (inputs/badges), `8px` (buttons), `12px` (cards/dropzone), `16px` (dialogs)
- Minimum target height: `36px` desktop compact controls, `40–44px` primary CTA / folder rows / tabs.
- Subtle 1px hairline borders; crisp elevation shadows only where separation matters.

## Accessibility & Anti-Patterns
- Zero emoji icons anywhere; use consistent 1.75px stroke outline SVGs with `aria-hidden="true"` when decorative and `aria-label` when standalone.
- Visible 2px focus ring (`:focus-visible`) on every interactive element, never obscured.
- Persistent error banners (`role="alert"`) with cause + recovery action; never auto-dismiss errors.
- Modals use native `<dialog>` (`showModal()`) with Tab containment, Escape dismissal, and focus restoration.
- Respect `prefers-reduced-motion: reduce` (disable non-essential transitions).
