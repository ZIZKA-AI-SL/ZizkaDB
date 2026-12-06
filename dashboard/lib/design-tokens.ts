/**
 * Design tokens for the dashboard.
 *
 * The signed-in product (dashboard, login, signup) styles from here only, so
 * every screen shares one look: the light ZizkaDB theme (light canvas, white
 * cards, deep-indigo sidebar, bright-indigo actions). Never write hex values
 * in a product component; add a token here instead.
 *
 * Colour semantics — deliberate, not decorative:
 *   success  healthy / create actions
 *   info     navigation, active state
 *   warning  needs attention
 *   danger   ACTUAL failures only
 */

export const colors = {
  // Light ZizkaDB theme, taken from the logo: a light canvas, white raised
  // surfaces, deep-indigo navigation and a bright indigo for everything
  // interactive. Same names as before, so every screen follows these values.
  bg: '#f4f5fb', // app canvas
  surface: '#ffffff', // cards, panels
  surfaceAlt: '#f8f8fd', // inputs, insets, code
  surfaceHover: '#eef0f8',
  border: '#e2e4f0', // hairline dividers/outlines
  borderStrong: '#c8cce0',

  text: '#2a2d45', // primary body text
  textStrong: '#16133d', // headings, key numbers
  textMuted: '#565b77', // secondary (AA on white and canvas)
  textFaint: '#636884', // labels/timestamps (AA on white)

  success: '#15803d', // positive / healthy
  successBg: '#dcf5e4',
  // Indigo is the interactive accent: active tab, focus ring, links, primary
  // buttons, chart events series. `info` keeps its name for existing callers.
  info: '#4f46e5',
  infoBg: '#eef0ff',
  warning: '#b45309',
  warningBg: '#fdf0d5',
  danger: '#c62828',
  dangerBg: '#fde4e4',
  accent: '#4f46e5',
  accentSoft: '#eef0ff',

  brand: '#1f1b52', // sidebar / navigation background
  onBrand: '#ffffff', // text and icons on brand or accent fills

  high: '#c2410c', // "high" severity: between warning and danger
  highBg: '#ffedd5',
  overlay: 'rgba(22, 19, 61, 0.45)', // dims the page behind dialogs
} as const

/**
 * Categorical colours for data (event types, series). Deeper shades so each
 * stays readable on white; red is reserved for errors.
 */
export const chartColors = {
  eventTypes: {
    user_message: '#64748b',
    llm_start: '#6366f1',
    llm_end: '#4338ca',
    tool_call: '#0891b2',
    tool_result: '#15803d',
    assistant_response: '#9333ea',
    agent_start: '#0d9488',
    agent_end: '#65a30d',
  } as Record<string, string>,
  palette: ['#0284c7', '#7c3aed', '#059669', '#d97706', '#db2777', '#2563eb', '#16a34a', '#c026d3', '#ca8a04', '#0d9488'],
  consumers: { workflow: '#c026d3', tool: '#0891b2', user: '#7c3aed' },
} as const

/** One soft elevation for cards and tiles; stronger for menus and dialogs. */
export const shadows = {
  card: '0 1px 2px rgba(22, 19, 61, 0.05)',
  raised: '0 12px 32px rgba(22, 19, 61, 0.14)',
} as const

export const radii = {
  sm: 6,
  md: 10,
  lg: 14,
  full: 9999,
} as const

/** Agent/health status vocabulary (from the product spec). */
export type StatusTone = 'healthy' | 'attention' | 'idle' | 'drift' | 'error'

export const STATUS_LABELS: Record<StatusTone, string> = {
  healthy: 'Healthy',
  attention: 'Needs attention',
  idle: 'No recent activity',
  drift: 'Agent drift detected',
  error: 'Errors detected',
}

export const STATUS_COLORS: Record<StatusTone, { fg: string; bg: string }> = {
  healthy: { fg: colors.success, bg: colors.successBg },
  attention: { fg: colors.warning, bg: colors.warningBg },
  idle: { fg: colors.textMuted, bg: colors.surfaceHover },
  drift: { fg: colors.warning, bg: colors.warningBg },
  error: { fg: colors.danger, bg: colors.dangerBg },
}

/** An agent is "active" if seen within this window (matches existing AgentCard logic). */
export const ACTIVE_WINDOW_MS = 5 * 60 * 1000
