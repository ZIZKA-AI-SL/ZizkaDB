import type { CSSProperties } from 'react'
import { M } from '@/components/marketing/marketing-theme'

/** Body copy on dark marketing/docs surfaces */
export const textOnDark: CSSProperties = { color: M.ink }

export const mutedOnDark: CSSProperties = { color: M.muted }

/** Body copy on white/light surfaces */
export const textOnLight: CSSProperties = { color: M.inkOnLight }

export const mutedOnLight: CSSProperties = { color: M.mutedOnLight }

/** Brand-aligned link (AA on the light theme). */
export const linkOnDark: CSSProperties = {
  color: M.link,
  fontWeight: 500,
  textDecoration: 'underline',
  textUnderlineOffset: 2,
}

export const linkButtonOnDark: CSSProperties = {
  ...linkOnDark,
  background: 'none',
  border: 'none',
  padding: 0,
  fontSize: 'inherit',
  fontFamily: 'inherit',
  cursor: 'pointer',
}

/** Inline code chip on dark pages — high-contrast light chip */
export const codeInlineLight: CSSProperties = {
  fontFamily: 'monospace',
  background: '#ffffff',
  color: M.inkOnLight,
  padding: '2px 6px',
  borderRadius: 4,
}

/** Inline code on dark background (no chip) */
export const codeMonoDark: CSSProperties = {
  fontFamily: 'monospace',
  color: M.inkSoft,
}

/** Inline code on white/light background (no chip) */
export const codeInlineOnLight: CSSProperties = {
  fontFamily: 'monospace',
  fontSize: 12.5,
  background: '#f1f5f9',
  color: M.inkOnLight,
  padding: '2px 6px',
  borderRadius: 4,
}

/** Dark surface chip used for FAQs / endpoint rows on docs. */
export const chipOnDark: CSSProperties = {
  padding: '14px 18px',
  background: M.surface,
  borderRadius: 10,
  border: `1px solid ${M.line}`,
}
