'use client'

import { StatusBadge } from '@/components/ui'
import { colors } from '@/lib/design-tokens'
import { formatNumber } from '@/lib/report'
import type { ReportSummary } from '@/lib/api'
import { KpiCard } from './KpiCard'

const HIGHLIGHT: Record<ReportSummary['health'], string> = {
  healthy: 'No runtime errors of note and behavior is consistent with the previous period.',
  attention: 'This agent needs attention: errors, failed checks or behavior are trending the wrong way.',
  idle: 'No activity was recorded for this agent in the selected period.',
  drift: 'Several behavior checks changed compared with the previous period. Review the changes below.',
  error: 'This agent has a high error rate or many failed checks for the period. Investigate below.',
}

/** What the verdict says about answer quality: measured only if checks were logged. */
function checksNote(s: ReportSummary): string {
  const c = s.checks
  if (!c || c.total === 0) return 'Answer quality is not measured: no check results were recorded.'
  if (c.failed === 0) return `All ${formatNumber(c.total)} checks passed.`
  return `${formatNumber(c.failed)} of ${formatNumber(c.total)} checks failed.`
}

/** Health verdict + highlight sentence + the KPI grid with period deltas. */
export function ExecutiveSummary({ summary }: { summary: ReportSummary }) {
  const s = summary
  const kpis = [
    {
      label: 'Total events',
      value: formatNumber(s.total_events),
      current: s.total_events,
      previous: s.previous.total_events,
      goodDirection: 'up' as const,
    },
    {
      label: 'Error rate',
      value: `${s.error_rate_pct}%`,
      current: s.error_rate_pct,
      previous: s.previous.error_rate_pct,
      goodDirection: 'down' as const,
      footnote: `${formatNumber(s.error_count)} error events`,
    },
    ...(s.checks && s.checks.total > 0
      ? [
          {
            label: 'Checks failed',
            value: `${s.checks.failed_pct}%`,
            current: s.checks.failed_pct,
            goodDirection: 'down' as const,
            footnote: `${formatNumber(s.checks.failed)} of ${formatNumber(s.checks.total)} checks`,
          },
        ]
      : []),
    {
      label: 'Sessions',
      value: formatNumber(s.sessions),
      current: s.sessions,
      previous: s.previous.sessions,
      goodDirection: 'up' as const,
    },
    {
      label: 'Event types',
      value: formatNumber(s.unique_event_types),
      goodDirection: 'neutral' as const,
    },
    {
      label: 'Active days',
      value: formatNumber(s.active_days),
      goodDirection: 'neutral' as const,
    },
  ]

  return (
    <section>
      <div className="flex items-center gap-3 mb-2 flex-wrap">
        <StatusBadge tone={s.health} />
        <p className="text-sm" style={{ color: colors.textMuted }}>
          {HIGHLIGHT[s.health]} {s.health !== 'idle' && checksNote(s)}
        </p>
      </div>
      <div className={`grid grid-cols-2 md:grid-cols-3 ${kpis.length > 5 ? 'lg:grid-cols-6' : 'lg:grid-cols-5'} gap-3`}>
        {kpis.map((k) => (
          <KpiCard key={k.label} {...k} />
        ))}
      </div>
    </section>
  )
}
