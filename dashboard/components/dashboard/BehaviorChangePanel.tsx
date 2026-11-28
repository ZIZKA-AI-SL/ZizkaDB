'use client'

import { useState } from 'react'
import { Check, Link2 } from 'lucide-react'
import type { BehaviorChange, BehaviorCheck, BehaviorContext, BehaviorPeriod } from '@/lib/api'
import { colors, radii } from '@/lib/design-tokens'
import { EmptyState } from '@/components/ui'

/**
 * Behavior change as measured checks. Every number and every flag comes from
 * the server (services/behavior_change.py); this file only lays them out.
 */

const GROUP_LABEL: Record<BehaviorCheck['group'], string> = {
  error_rate: 'Errors',
  tool_error_rate: 'Tool errors',
  event_type: 'Event types',
  tool: 'Tools / APIs',
  transition: 'Steps',
  session_events: 'Sessions',
  session_duration: 'Sessions',
}

const WINDOW_LABEL: Record<string, string> = {
  '24h': 'Last 24 hours',
  '7d': 'Last 7 days',
  '30d': 'Last 30 days',
  '90d': 'Last 90 days',
  custom: 'Selected period',
}

const PREVIOUS_LABEL: Record<string, string> = {
  '24h': 'the 24 hours before',
  '7d': 'the 7 days before',
  '30d': 'the 30 days before',
  '90d': 'the 90 days before',
  custom: 'the period before',
}

const n = (v: number) => v.toLocaleString('en-US')

export function formatUtc(iso: string): string {
  const d = new Date(iso)
  const date = d.toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC' })
  const time = d.toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', timeZone: 'UTC' })
  return `${date} ${time}`
}

function value(c: BehaviorCheck, side: 'previous' | 'current'): string {
  const v = c[side].value
  if (v === null || v === undefined) return '—'
  if (c.unit === '%') return `${v}%`
  if (c.unit === 'seconds') return `${v}s`
  return `${v}`
}

function counts(c: BehaviorCheck, side: 'previous' | 'current'): string {
  const s = c[side]
  if (c.kind === 'mean') return `${n(s.sessions ?? 0)} sessions`
  return `${n(s.count ?? 0)} of ${n(s.of ?? 0)} ${c.counted_in}`
}

export function changeText(c: BehaviorCheck): string {
  if (c.kind === 'appeared') return 'new'
  if (c.kind === 'stopped') return 'stopped'
  if (c.change === null) return '—'
  const sign = c.change > 0 ? '+' : ''
  return c.change_unit === 'pp' ? `${sign}${c.change} pts` : `${sign}${c.change}%`
}

function PeriodCard({ label, period }: { label: string; period: BehaviorPeriod }) {
  return (
    <div
      className="p-3 flex-1 min-w-[220px]"
      style={{ background: colors.surface, border: `1px solid ${colors.border}`, borderRadius: radii.md }}
    >
      <div className="text-xs mb-1" style={{ color: colors.textFaint }}>
        {label}
      </div>
      <div className="text-sm font-mono" style={{ color: colors.text }}>
        {formatUtc(period.from)} → {formatUtc(period.to)} UTC
      </div>
      <div className="text-xs mt-1 font-mono" style={{ color: colors.textMuted }}>
        {n(period.events)} events · {n(period.sessions)} sessions · {n(period.errors)} errors
      </div>
    </div>
  )
}

function CheckRow({ check }: { check: BehaviorCheck }) {
  const tone = check.flagged ? colors.warning : colors.textMuted
  return (
    <div className="px-4 py-3 flex flex-wrap items-start gap-x-4 gap-y-1" data-testid="behavior-check">
      <div className="flex-1 min-w-[240px]">
        <div className="flex items-baseline gap-2">
          <span className="text-xs uppercase tracking-wider shrink-0" style={{ color: colors.textFaint }}>
            {GROUP_LABEL[check.group]}
          </span>
          <span className="text-sm truncate" style={{ color: colors.text }} title={check.metric}>
            {check.metric}
          </span>
        </div>
        <div className="text-xs mt-1" style={{ color: colors.textFaint }}>
          Rule: {check.rule}
          {check.z !== null && <> · |z| = {Math.abs(check.z)}</>}
        </div>
      </div>
      <div className="text-right font-mono shrink-0">
        <div className="text-sm" style={{ color: colors.text }}>
          {value(check, 'previous')} → {value(check, 'current')}
        </div>
        <div className="text-xs" style={{ color: colors.textFaint }}>
          {counts(check, 'previous')} → {counts(check, 'current')}
        </div>
      </div>
      <div className="w-24 text-right text-sm font-semibold font-mono shrink-0" style={{ color: tone }}>
        {changeText(check)}
      </div>
    </div>
  )
}

function CheckList({ checks }: { checks: BehaviorCheck[] }) {
  return (
    <div
      className="divide-y"
      style={{ background: colors.surface, border: `1px solid ${colors.border}`, borderRadius: radii.md, borderColor: colors.border }}
    >
      {checks.map((c) => (
        <CheckRow key={`${c.group}:${c.key}`} check={c} />
      ))}
    </div>
  )
}

function ContextList({ items }: { items: BehaviorContext[] }) {
  const versions = items.filter((i) => i.group === 'agent_version')
  const volume = items.find((i) => i.group === 'volume')
  if (!volume && versions.length === 0) return null
  return (
    <div className="text-xs space-y-1" style={{ color: colors.textMuted }}>
      {volume && (
        <div>
          Events recorded: {n(volume.previous)} → {n(volume.current)}
          {volume.change !== null && volume.change !== undefined && ` (${volume.change > 0 ? '+' : ''}${volume.change}%)`}
        </div>
      )}
      {versions.map((v) => (
        <div key={v.metric}>
          {v.metric}: {n(v.previous)} → {n(v.current)} events
          {v.new && (
            <span style={{ color: colors.warning }}>
              {' '}· new in this period{v.first_seen ? `, first seen ${formatUtc(v.first_seen)} UTC` : ''}
            </span>
          )}
        </div>
      ))}
    </div>
  )
}

function CopyLink({ href }: { href: string | null }) {
  const [copied, setCopied] = useState(false)
  if (!href) return null
  return (
    <button
      type="button"
      onClick={() => {
        void navigator.clipboard?.writeText(href).then(() => {
          setCopied(true)
          setTimeout(() => setCopied(false), 1500)
        })
      }}
      className="inline-flex items-center gap-1.5 px-2.5 py-1 text-xs"
      style={{ color: colors.textMuted, border: `1px solid ${colors.border}`, borderRadius: radii.md }}
      title="Link that reopens exactly these two periods"
    >
      {copied ? <Check size={12} /> : <Link2 size={12} />}
      {copied ? 'Copied' : 'Copy link'}
    </button>
  )
}

export function BehaviorChangePanel({
  data,
  permalink,
  pinned,
  onUnpin,
}: {
  data: BehaviorChange
  permalink: string | null
  pinned: boolean
  onUnpin: () => void
}) {
  const [showAll, setShowAll] = useState(false)
  const label = WINDOW_LABEL[data.window] ?? 'Selected period'
  const before = PREVIOUS_LABEL[data.window] ?? 'the period before'

  const periods = (
    <div className="flex flex-wrap gap-3">
      <PeriodCard label={label} period={data.current} />
      <PeriodCard label={`Compared with ${before}`} period={data.previous} />
    </div>
  )

  const pinnedNote = pinned && (
    <div className="text-xs" style={{ color: colors.textMuted }}>
      Showing a fixed period from a link.{' '}
      <button type="button" className="underline" onClick={onUnpin} style={{ color: colors.text }}>
        Show the latest instead
      </button>
    </div>
  )

  if (data.status !== 'ok') {
    return (
      <div className="space-y-4">
        {periods}
        {pinnedNote}
        <EmptyState title="Not enough data to compare" description={data.message ?? ''} />
      </div>
    )
  }

  const flagged = data.checks.filter((c) => c.flagged)
  const unchanged = data.checks.filter((c) => !c.flagged)

  return (
    <div className="space-y-5">
      {periods}
      {pinnedNote}

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <div className="text-base font-semibold" style={{ color: colors.textStrong }}>
            {flagged.length === 0
              ? `No changes flagged in ${n(data.summary.checks)} checks`
              : `${flagged.length} of ${n(data.summary.checks)} checks changed`}
          </div>
          <div className="text-xs mt-0.5" style={{ color: colors.textFaint }}>
            Every number is counted from the recorded events. The same link always shows the same result.
          </div>
        </div>
        <CopyLink href={permalink} />
      </div>

      {flagged.length > 0 && <CheckList checks={flagged} />}

      <ContextList items={data.context} />

      {unchanged.length > 0 && (
        <div>
          <button
            type="button"
            onClick={() => setShowAll((v) => !v)}
            className="text-xs underline mb-2"
            style={{ color: colors.textMuted }}
          >
            {showAll ? 'Hide' : 'Show'} the {n(unchanged.length)} checks that did not change
          </button>
          {showAll && <CheckList checks={unchanged} />}
        </div>
      )}

      <details className="text-xs" style={{ color: colors.textFaint }}>
        <summary className="cursor-pointer">How checks are flagged</summary>
        <ul className="mt-2 space-y-1" style={{ listStyle: 'disc', paddingLeft: '1.25rem' }}>
          <li>Each period needs at least {data.rules.min_events_per_period} events; averages per session need at least {data.rules.min_sessions_per_period} sessions on each side.</li>
          <li>A change is flagged only when it is large enough and at least {data.rules.min_z} standard errors (|z|) from no change, so normal variation at that sample size is not flagged.</li>
          <li>Error rate: at least {data.rules.error_rate_min_change_pp} points. Shares of event types, steps and tools: at least {data.rules.share_min_change_pp} points. A tool&apos;s error rate: at least {data.rules.tool_error_min_change_pp} points with {data.rules.tool_error_min_calls}+ calls on each side.</li>
          <li>New or stopped: at least {data.rules.appear_min_count} occurrences on the side where it exists.</li>
          <li>Events per session: at least {data.rules.session_events_min_change_pct}% change. Session duration: at least {data.rules.session_duration_min_change_pct}%.</li>
          <li>Preset periods end on a whole UTC hour. A session counts in the period it started in.</li>
        </ul>
      </details>
    </div>
  )
}
