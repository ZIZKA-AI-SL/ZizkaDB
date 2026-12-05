import { BRAND, BRAND_DARK, BRAND_INK, BRAND_LIGHT, BRAND_MUTED, BRAND_PALE } from '@/components/brand'
import { colors, shadows } from '@/lib/design-tokens'

/**
 * Public site palette: the light ZizkaDB theme shared with the product
 * (soft canvas, white cards, indigo actions; values from lib/design-tokens).
 *
 * `ink`/`muted`/`line` are for the light page. The hero band, final call to
 * action and footer sit on the deep-indigo brand colour and use the `onDark*`
 * tokens instead. The `*OnLight` names are kept as aliases for older callers.
 *
 * Contrast targets (WCAG 2.2 AA): body >= 4.5:1, UI/large >= 3:1.
 */
export const M = {
  brand: BRAND,
  brandDark: BRAND_DARK,
  brandLight: BRAND_LIGHT,
  brandPale: BRAND_PALE,
  brandInk: BRAND_INK,

  bg: colors.bg,
  bgElevated: colors.surface,
  surface: colors.surface,
  surfaceHover: colors.surfaceHover,
  surfaceAlt: colors.surfaceAlt,

  ink: colors.textStrong,
  inkSoft: colors.text,
  muted: colors.textMuted,
  faint: colors.textFaint,
  line: colors.border,
  lineStrong: colors.borderStrong,
  link: BRAND_MUTED,
  linkHover: BRAND_DARK,

  /** Text and lines on the deep-indigo brand band. */
  onDark: '#ffffff',
  onDarkSoft: 'rgba(255,255,255,0.86)',
  onDarkMuted: 'rgba(255,255,255,0.72)',
  onDarkLine: 'rgba(255,255,255,0.16)',

  inkOnLight: colors.textStrong,
  mutedOnLight: colors.textMuted,
  faintOnLight: colors.textFaint,
  lineOnLight: colors.border,
  lineStrongOnLight: colors.borderStrong,
  linkOnLight: BRAND_MUTED,

  success: colors.success,
  successOnDark: '#86efac',
  successBg: colors.successBg,
  danger: colors.danger,
  dangerBg: colors.dangerBg,
  warn: colors.warning,
  warnBg: colors.warningBg,
  accentSoft: colors.accentSoft,

  heroBg: `linear-gradient(150deg, ${BRAND_INK} 0%, #2a2470 55%, #3b3399 100%)`,
  heroGlowOrange: 'radial-gradient(ellipse 80% 60% at 20% 20%, rgba(129,140,248,0.22) 0%, transparent 55%)',
  heroGlowBlue: 'radial-gradient(ellipse 70% 50% at 85% 30%, rgba(165,180,252,0.12) 0%, transparent 55%)',
  heroBorder: 'rgba(255,255,255,0.12)',
  previewBg: colors.surface,
  previewBorder: colors.border,
  previewSurface: colors.surfaceAlt,

  /** Legacy aliases. */
  wash: colors.surfaceAlt,
  blue: BRAND,
  bluePale: colors.accentSoft,
} as const

export const container = (max = 960) => ({ maxWidth: max, margin: '0 auto' } as const)

export const h2 = {
  fontSize: 34,
  fontWeight: 700,
  letterSpacing: -0.6,
  color: M.ink,
  margin: '0 0 12px',
  textAlign: 'center' as const,
  lineHeight: 1.25,
}

export const h2OnLight = { ...h2, color: M.inkOnLight }

export const sectionTitle = {
  fontSize: 13,
  fontWeight: 700,
  letterSpacing: 0.5,
  color: BRAND_MUTED,
  textAlign: 'center' as const,
  margin: '0 0 8px',
  textTransform: 'uppercase' as const,
}

export const sectionTitleOnLight = {
  ...sectionTitle,
  color: M.linkOnLight,
}

export const card = {
  background: M.surface,
  borderRadius: 16,
  border: `1px solid ${M.line}`,
  boxShadow: shadows.card,
} as const

export const cardOnLight = {
  background: M.surface,
  borderRadius: 16,
  border: `1px solid ${M.lineOnLight}`,
  boxShadow: shadows.card,
} as const

export const lead = {
  fontSize: 17,
  color: M.muted,
  lineHeight: 1.65,
  textAlign: 'center' as const,
  maxWidth: 580,
  margin: '0 auto 40px',
}

export const leadOnLight = { ...lead, color: M.mutedOnLight }

export const primaryBtn = {
  display: 'inline-flex' as const,
  alignItems: 'center' as const,
  justifyContent: 'center' as const,
  gap: 8,
  padding: '14px 28px',
  background: `linear-gradient(135deg, ${BRAND} 0%, ${BRAND_DARK} 100%)`,
  color: '#fff',
  borderRadius: 12,
  textDecoration: 'none',
  fontWeight: 700,
  fontSize: 15,
  border: 'none',
  cursor: 'pointer',
  boxShadow: '0 4px 16px rgba(79,70,229,0.28)',
}

export const secondaryBtn = {
  display: 'inline-flex' as const,
  alignItems: 'center' as const,
  justifyContent: 'center' as const,
  gap: 8,
  padding: '14px 24px',
  background: M.surface,
  color: BRAND_MUTED,
  borderRadius: 12,
  textDecoration: 'none',
  fontWeight: 600,
  fontSize: 15,
  border: `1px solid ${M.lineStrong}`,
}

export const ghostBtn = {
  display: 'inline-flex' as const,
  alignItems: 'center' as const,
  gap: 8,
  padding: '14px 24px',
  background: M.surface,
  color: M.inkSoft,
  borderRadius: 12,
  textDecoration: 'none',
  fontWeight: 600,
  fontSize: 15,
  border: `1px solid ${M.lineStrong}`,
}

export const outlineBtn = {
  display: 'inline-flex' as const,
  alignItems: 'center' as const,
  gap: 8,
  padding: '12px 20px',
  background: 'transparent',
  color: M.inkSoft,
  borderRadius: 10,
  textDecoration: 'none',
  fontWeight: 600,
  fontSize: 14,
  border: `1px solid ${M.lineStrong}`,
}

export const outlineBtnOnLight = {
  ...outlineBtn,
  color: M.inkOnLight,
  background: '#fff',
  border: `1px solid ${M.lineStrongOnLight}`,
}

export const secondaryBtnOnLight = {
  ...secondaryBtn,
  background: M.surface,
  color: M.inkOnLight,
  border: `1px solid ${M.lineStrongOnLight}`,
}

export const pricingCardShell = {
  background: M.surface,
  borderRadius: 16,
  padding: '28px 24px',
  height: '100%',
  display: 'flex',
  flexDirection: 'column',
  border: `1px solid ${M.line}`,
} as const

export function pricingCtaStyle(filled: boolean) {
  return {
    padding: '11px 16px',
    borderRadius: 10,
    textDecoration: 'none',
    fontWeight: 600,
    fontSize: 14,
    background: filled ? BRAND : 'transparent',
    color: filled ? '#fff' : M.inkSoft,
    border: filled ? 'none' : `1px solid ${M.lineStrong}`,
    transition: 'opacity 0.15s ease, box-shadow 0.15s ease',
    boxShadow: filled ? '0 4px 14px rgba(79,70,229,0.22)' : 'none',
  } as const
}

/** Shared panel for signup/login on dark marketing shell. */
export const authPanel = {
  background: M.surface,
  borderRadius: 16,
  padding: '28px 24px',
  border: `1px solid ${M.line}`,
  boxShadow: shadows.raised,
} as const

/** Buttons on the deep-indigo band (hero, final call to action). */
export const onDarkPrimaryBtn = {
  ...primaryBtn,
  background: '#ffffff',
  color: BRAND_INK,
  boxShadow: '0 4px 18px rgba(0,0,0,0.18)',
}

export const onDarkSecondaryBtn = {
  ...secondaryBtn,
  background: 'rgba(255,255,255,0.08)',
  color: '#ffffff',
  border: '1px solid rgba(255,255,255,0.32)',
}
