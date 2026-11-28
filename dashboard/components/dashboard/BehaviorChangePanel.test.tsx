import { describe, expect, it, vi } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'
import { BehaviorChangePanel, changeText } from './BehaviorChangePanel'
import type { BehaviorChange, BehaviorCheck } from '@/lib/api'

const RULES = {
  min_events_per_period: 100, min_sessions_per_period: 10, min_z: 3, error_rate_min_change_pp: 1,
  share_min_change_pp: 5, appear_min_count: 5, tool_error_min_calls: 20, tool_error_min_change_pp: 5,
  session_events_min_change_pct: 20, session_duration_min_change_pct: 25,
}

const errorRate: BehaviorCheck = {
  group: 'error_rate', key: 'error_rate', metric: 'Error rate of all events', kind: 'rate',
  previous: { value: 1.7, count: 68, of: 4000 }, current: { value: 3, count: 120, of: 4000 },
  unit: '%', change: 1.3, change_unit: 'pp', z: 3.84, flagged: true,
  rule: 'flag if the change is at least 1 points and |z| ≥ 3', counted_in: 'events',
}

const steady: BehaviorCheck = {
  ...errorRate, group: 'event_type', key: 'tool_call', metric: 'Share of events that are tool_call',
  kind: 'share', change: 0.2, z: 0.4, flagged: false,
}

const base: BehaviorChange = {
  agent: 'bot', status: 'ok', window: '7d',
  current: { from: '2026-11-21T14:00:00Z', to: '2026-11-28T14:00:00Z', events: 4000, errors: 120, sessions: 300 },
  previous: { from: '2026-11-14T14:00:00Z', to: '2026-11-21T14:00:00Z', events: 4000, errors: 68, sessions: 290 },
  rules: RULES,
  checks: [errorRate, steady],
  context: [
    { group: 'volume', metric: 'Events recorded', previous: 4000, current: 4000, change: 0, change_unit: '%' },
    { group: 'agent_version', metric: 'Agent version v13', previous: 0, current: 4000, new: true, first_seen: '2026-11-21T09:00:00Z' },
  ],
  summary: { checks: 2, flagged: 1 },
}

describe('BehaviorChangePanel', () => {
  it('shows both periods with exact bounds and counts', () => {
    render(<BehaviorChangePanel data={base} permalink={null} pinned={false} onUnpin={() => {}} />)
    expect(screen.getByText('Last 7 days')).toBeTruthy()
    expect(screen.getByText('Compared with the 7 days before')).toBeTruthy()
    expect(screen.getByText(/21 Nov 2026 14:00 → 28 Nov 2026 14:00 UTC/)).toBeTruthy()
    expect(screen.getByText(/4,000 events · 300 sessions · 120 errors/)).toBeTruthy()
  })

  it('lists flagged checks with the numbers on both sides, not a score', () => {
    render(<BehaviorChangePanel data={base} permalink={null} pinned={false} onUnpin={() => {}} />)
    expect(screen.getByText('1 of 2 checks changed')).toBeTruthy()
    expect(screen.getByText('1.7% → 3%')).toBeTruthy()
    expect(screen.getByText('68 of 4,000 events → 120 of 4,000 events')).toBeTruthy()
    expect(screen.getByText('+1.3 pts')).toBeTruthy()
    expect(screen.queryByText(/behavior change %|drift score/i)).toBeNull()
    // Unchanged checks stay hidden until asked for.
    expect(screen.queryByText('Share of events that are tool_call')).toBeNull()
    fireEvent.click(screen.getByText(/Show the 1 checks that did not change/))
    expect(screen.getByText('Share of events that are tool_call')).toBeTruthy()
  })

  it('names a new agent version as context', () => {
    render(<BehaviorChangePanel data={base} permalink={null} pinned={false} onUnpin={() => {}} />)
    expect(screen.getByText(/new in this period, first seen 21 Nov 2026 09:00 UTC/)).toBeTruthy()
  })

  it('shows the server message when a period is too small', () => {
    const data: BehaviorChange = {
      ...base, status: 'insufficient_data', checks: [], context: [], summary: { checks: 0, flagged: 0 },
      message: 'Each period needs at least 100 events to compare.',
    }
    render(<BehaviorChangePanel data={data} permalink={null} pinned={false} onUnpin={() => {}} />)
    expect(screen.getByText('Not enough data to compare')).toBeTruthy()
    expect(screen.getByText('Each period needs at least 100 events to compare.')).toBeTruthy()
  })

  it('offers to go back to the latest period when opened from a link', () => {
    const onUnpin = vi.fn()
    render(<BehaviorChangePanel data={base} permalink="https://x/y" pinned onUnpin={onUnpin} />)
    fireEvent.click(screen.getByText('Show the latest instead'))
    expect(onUnpin).toHaveBeenCalled()
    expect(screen.getByText('Copy link')).toBeTruthy()
  })
})

describe('changeText', () => {
  it('formats each kind', () => {
    expect(changeText(errorRate)).toBe('+1.3 pts')
    expect(changeText({ ...errorRate, kind: 'appeared' })).toBe('new')
    expect(changeText({ ...errorRate, kind: 'stopped' })).toBe('stopped')
    expect(changeText({ ...errorRate, kind: 'mean', change: -22.5, change_unit: '%' })).toBe('-22.5%')
  })
})
