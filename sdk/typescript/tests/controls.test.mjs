/**
 * Controls: review records, suspend switch, change register, thresholds,
 * per-person export and erase, and redaction before an event is sent.
 */
import { createHash } from 'node:crypto'
import { afterAll, afterEach, beforeEach, describe, expect, it } from 'vitest'

const _originalFetch = globalThis.fetch
process.env.ZIZKADB_TELEMETRY = 'false'

import { AgentSuspendedError, ZizkaDB } from '../src/index.ts'

const LOGGED = { event_id: 'e-9', timestamp: '2026-12-01T00:00:00Z', sequence_no: 9, checksum: 'c' }
const ENV = ['ZIZKADB_HOST', 'AGENTDB_HOST', 'ZIZKADB_REDACT', 'ZIZKADB_REDACT_KEYS', 'ZIZKADB_AGENT_VERSION']
let saved = {}
let calls = []

function mock(response) {
  calls = []
  globalThis.fetch = async (url, init) => {
    const u = new URL(url)
    calls.push({
      method: init.method, path: u.pathname, search: u.search,
      body: init.body ? JSON.parse(init.body) : undefined,
    })
    return new Response(JSON.stringify(response), { status: 200, headers: { 'Content-Type': 'application/json' } })
  }
}

const db = (extra = {}) => new ZizkaDB({ apiKey: 'zizkadb_live_test', host: 'https://example.test', ...extra })

beforeEach(() => {
  saved = Object.fromEntries(ENV.map((k) => [k, process.env[k]]))
  for (const k of ENV) delete process.env[k]
})
afterEach(() => {
  for (const k of ENV) {
    if (saved[k] === undefined) delete process.env[k]
    else process.env[k] = saved[k]
  }
})
afterAll(() => { globalThis.fetch = _originalFetch })

describe('human review', () => {
  it('logs a review as a child of the decision', async () => {
    mock(LOGGED)
    await db().logReview({ agent: 'loan-agent', decisionId: 'd-1', decision: 'overridden', reviewer: 'anna', reason: 'misread' })
    expect(calls[0].path).toBe('/v1/events')
    expect(calls[0].body.event).toBe('review')
    expect(calls[0].body.parent_id).toBe('d-1')
    expect(calls[0].body.data).toEqual({ decision: 'overridden', reviewer: 'anna', reason: 'misread' })
  })

  it('rejects an unknown decision and a missing reviewer', async () => {
    mock(LOGGED)
    await expect(db().logReview({ agent: 'a', decisionId: 'd', decision: 'maybe', reviewer: 'x' })).rejects.toThrow()
    await expect(db().logReview({ agent: 'a', decisionId: 'd', decision: 'approved', reviewer: ' ' })).rejects.toThrow()
    expect(calls).toHaveLength(0)
  })

  it('sends decision events as repeated query parameters', async () => {
    mock({})
    await db().oversight({ agent: 'loan-agent', decisionEvents: ['decision', 'offer'] })
    expect(calls[0].path).toBe('/v1/compliance/agents/loan-agent/oversight')
    expect(calls[0].search).toBe('?decision_events=decision&decision_events=offer')
  })
})

describe('suspend switch', () => {
  it('guard throws while suspended', async () => {
    mock({ suspended: true, reason: 'wrong rates', suspended_by: 'anna', suspended_at: '2026-12-01' })
    const err = await db().guard('loan-agent').catch((e) => e)
    expect(err).toBeInstanceOf(AgentSuspendedError)
    expect(err.status.reason).toBe('wrong rates')
    expect(calls[0].path).toBe('/v1/compliance/agents/loan-agent/status')
  })

  it('guard passes and isSuspended is false while running', async () => {
    mock({ suspended: false })
    await expect(db().guard('a')).resolves.toBeUndefined()
    expect(await db().isSuspended('a')).toBe(false)
  })

  it('suspend and resume post a reason', async () => {
    mock({})
    await db().suspend('loan-agent', 'investigating')
    await db().resume('loan-agent', 'fixed')
    expect(calls.map((c) => [c.method, c.path, c.body])).toEqual([
      ['POST', '/v1/compliance/agents/loan-agent/suspend', { reason: 'investigating' }],
      ['POST', '/v1/compliance/agents/loan-agent/resume', { reason: 'fixed' }],
    ])
  })
})

describe('change register and thresholds', () => {
  it('hashes the prompt and never sends it', async () => {
    mock({})
    await db().logChange({ agent: 'loan-agent', version: '2.4', summary: 'New model', prompt: 'You are a credit agent', approvedBy: 'cro' })
    const body = calls[0].body
    expect(calls[0].path).toBe('/v1/compliance/agents/loan-agent/changes')
    expect(body.prompt_sha256).toBe(createHash('sha256').update('You are a credit agent').digest('hex'))
    expect(JSON.stringify(body)).not.toContain('You are a credit agent')
    expect(body.approved_by).toBe('cro')
  })

  it('declares a threshold with PUT', async () => {
    mock({})
    await db().setThreshold({ agent: 'loan-agent', check: 'cites source', minPassPct: 95, minSamples: 50 })
    expect(calls[0].method).toBe('PUT')
    expect(calls[0].path).toBe('/v1/compliance/agents/loan-agent/thresholds/cites%20source')
    expect(calls[0].body).toEqual({ min_pass_pct: 95, min_samples: 50, note: null })
  })
})

describe('people affected', () => {
  it('exports and erases by metadata.subject_id', async () => {
    mock({ deleted_events: 2, message: 'ok' })
    await db().exportSubject('cust/42')
    const out = await db().eraseSubject('cust/42')
    expect(calls[0].path).toBe('/v1/compliance/subjects/cust%2F42/export')
    expect(calls[1].method).toBe('DELETE')
    expect(calls[1].body).toEqual({ filter_key: 'subject_id', filter_value: 'cust/42', field: 'metadata' })
    expect(out.deletedEvents).toBe(2)
  })
})

describe('redaction', () => {
  it('masks patterns and keys before sending', async () => {
    mock(LOGGED)
    await db({ redact: ['email', 'iban', 'card'], redactKeys: ['customer_name'] }).log({
      agent: 'loan-agent', event: 'decision',
      data: {
        note: 'write to jan@example.com about DE89 3704 0044 0532 0130 00',
        customer_name: 'Jan Novak',
        nested: [{ password: 'hunter2' }],
        order: '4111 1111 1111 1112',
      },
      metadata: { subject_id: 'jan@example.com', channel: 'mail to jan@example.com' },
    })
    const body = calls[0].body
    const sent = JSON.stringify(body.data)
    expect(sent).not.toContain('jan@example.com')
    expect(sent).not.toContain('DE89')
    expect(sent).not.toContain('hunter2')
    expect(body.data.customer_name).toBe('[REDACTED]')
    expect(body.data.order).toBe('4111 1111 1111 1112')
    expect(body.metadata.subject_id).toBe('jan@example.com')
    expect(body.metadata.channel).toBe('mail to [REDACTED:email]')
    expect(body.metadata.sdk_redacted).toBe(5)
  })

  it('reads ZIZKADB_REDACT and applies to batches', async () => {
    process.env.ZIZKADB_REDACT = 'email'
    mock({ written: 1, failed: 0, results: [] })
    await db().logBatch([{ agent: 'a', event: 'e', data: { to: 'x@y.eu' } }])
    expect(calls[0].body.events[0].data).toEqual({ to: '[REDACTED:email]' })
  })

  it('is off by default', async () => {
    mock(LOGGED)
    await db().log({ agent: 'a', event: 'e', data: { to: 'x@y.eu', password: 'p' } })
    expect(calls[0].body.data).toEqual({ to: 'x@y.eu', password: 'p' })
  })

  it('rejects an unknown pattern', () => {
    expect(() => db({ redact: ['passport'] })).toThrow(/Unknown redact pattern/)
  })
})
