'use client'

import { Activity } from 'lucide-react'
import { colors, radii } from '@/lib/design-tokens'
import type { BehaviorChange, ReportSummary } from '@/lib/api'
import { changeText } from '@/components/dashboard/BehaviorChangePanel'

function side(v: number | null, unit: string): string {
  if (v === null || v === undefined) return '—'
  return unit === '%' ? `${v}%` : unit === 'seconds' ? `${v}s` : `${v}`
}

/**
 * Measured behavior changes of the report period against the period of the
 * same length before it, plus the footnote that discloses how errors count.
 */
export function ReliabilitySection({
  change,
  summary,
}: {
  change: BehaviorChange | null
  summary: ReportSummary
}) {
  const flagged = change?.status === 'ok' ? change.checks.filter((c) => c.flagged) : []
  return (
    <div
      style={{ background: colors.surface, border: `1px solid ${colors.border}`, borderRadius: radii.lg }}
    >
      <div className="px-4 py-3 flex items-center gap-2" style={{ borderBottom: `1px solid ${colors.border}` }}>
        <Activity size={14} style={{ color: colors.textMuted }} />
        <h3 className="text-sm font-medium" style={{ color: colors.textStrong }}>
          Behavior &amp; reliability
        </h3>
      </div>

      <div className="p-4 space-y-4">
        {change?.status === 'ok' ? (
          <div>
            <div className="text-lg font-semibold" style={{ color: flagged.length ? colors.warning : colors.textStrong }}>
              {flagged.length === 0
                ? `No behavior changes flagged in ${change.summary.checks} checks`
                : `${flagged.length} of ${change.summary.checks} behavior checks changed`}
            </div>
            <p className="text-xs mt-1" style={{ color: colors.textMuted }}>
              Compared with the period of the same length before this one
              ({change.previous.events.toLocaleString('en-US')} events then,{' '}
              {change.current.events.toLocaleString('en-US')} now).
            </p>
            {flagged.length > 0 && (
              <div className="mt-3 divide-y" style={{ border: `1px solid ${colors.border}`, borderRadius: radii.md, borderColor: colors.border }}>
                {flagged.slice(0, 8).map((c) => (
                  <div key={`${c.group}:${c.key}`} className="px-4 py-2 flex items-center gap-3">
                    <span className="flex-1 min-w-0 text-sm truncate" style={{ color: colors.text }} title={c.metric}>
                      {c.metric}
                    </span>
                    <span className="text-xs font-mono shrink-0" style={{ color: colors.textMuted }}>
                      {side(c.previous.value, c.unit)} → {side(c.current.value, c.unit)}
                    </span>
                    <span className="w-20 text-right text-sm font-mono shrink-0" style={{ color: colors.warning }}>
                      {changeText(c)}
                    </span>
                  </div>
                ))}
              </div>
            )}
          </div>
        ) : (
          <p className="text-sm" style={{ color: colors.textMuted }}>
            {change?.message ?? 'Not enough data before this period to compare behavior.'}
          </p>
        )}

        <p className="text-xs" style={{ color: colors.textFaint }}>
          Error rate is {summary.error_rate_pct}% ({summary.error_count} of {summary.total_events}).
          An event counts as an error when its type contains &ldquo;error&rdquo;/&ldquo;fail&rdquo; or
          its data carries an <code>error</code> field.
        </p>
      </div>
    </div>
  )
}
