/**
 * ZizkaDB TypeScript SDK
 *
 * @example
 * import { ZizkaDB } from 'zizkadb-sdk'
 *
 * // Cloud
 * const db = new ZizkaDB({ apiKey: 'zizkadb_live_xxxx' })
 *
 * // Self-hosted
 * const db = new ZizkaDB({ host: 'http://localhost:8000' })
 *
 * // Log an event
 * const result = await db.log({
 *   agent: 'my-bot',
 *   event: 'tool_call',
 *   data: { tool: 'search', query: '...' },
 * })
 *
 * // Why did something happen?
 * const chain = await db.why(result.eventId)
 * chain.print()
 */

import type {
  ZizkaDBConfig,
  BatchEvent,
  BatchResult,
  AgentEvent,
  AgentInfo,
  AgentState,
  AtOptions,
  CausalChain,
  ChainHead,
  ChainVerification,
  ImpactNode,
  ImpactTree,
  LogForkOptions,
  LogOptions,
  LogToolOptions,
  LogToolResultOptions,
  LogCheckOptions,
  LogApiOptions,
  LogResult,
  QueryOptions,
  SearchOptions,
} from './types'
import { ZizkaDBError, AuthError, NotFoundError, AgentScopeError, RateLimitError, AgentSuspendedError } from './types'
import type { LogChangeOptions, LogReviewOptions, SetThresholdOptions } from './types'
import { Redactor } from './redaction'
import { LineageContext, resolveLogLineage, recordLogResult, getLineageState } from './context'
import { readEnv } from './env'
import packageJson from '../package.json'

export * from './types'
export { LineageContext } from './context'
export { Redactor } from './redaction'
export type { RedactPattern } from './redaction'
export { instrument, zizkadbMiddleware } from './instrument'
export type { Instrumentation, InstrumentOptions, InstrumentTarget, MiddlewareOptions } from './instrument'
export { capture, CapturedRun } from './testing'
export type { CapturedEvent, CaptureOptions } from './testing'

const CLOUD_HOST = 'https://db.zizka.ai'
const TELEMETRY_URL = 'https://db.zizka.ai/v1/telemetry'
export const SDK_VERSION = packageJson.version
const DEFAULT_DEV_API_KEY = 'zizkadb_dev_local'

function isLocalHost(host: string): boolean {
  const h = host.toLowerCase()
  return h.includes('localhost') || h.includes('127.0.0.1') || h.includes('0.0.0.0')
}


/** ZIZKADB_API_KEY preferred; AGENTDB_API_KEY for legacy managed-cloud users. */
function apiKeyFromEnv(): string | undefined {
  return readEnv('ZIZKADB_API_KEY') ?? readEnv('AGENTDB_API_KEY')
}

function logHintsEnabled(baseUrl: string): boolean {
  const quiet = (readEnv('ZIZKADB_QUIET') ?? '').toLowerCase()
  if (['1', 'true', 'yes', 'on'].includes(quiet)) return false
  if (['1', 'true', 'yes', 'on'].includes((readEnv('ZIZKADB_LOG_HINTS') ?? '').toLowerCase())) {
    return true
  }
  return isLocalHost(baseUrl)
}

function emitLogHint(baseUrl: string, eventId: string): void {
  if (logHintsEnabled(baseUrl)) {
    console.error(`  → zizkadb why ${eventId}`)
  }
}

interface EventWriteResponse {
  event_id: string
  timestamp: string
  sequence_no: number
  checksum: string
  index_status?: string
  indexed?: boolean
  chain_hash?: string | null
  duplicate?: boolean
}

function parseLogResult(response: EventWriteResponse): LogResult {
  return {
    eventId: response.event_id,
    timestamp: new Date(response.timestamp),
    sequenceNo: response.sequence_no,
    checksum: response.checksum,
    indexStatus: response.index_status ?? (response.indexed ? 'indexed' : 'failed'),
    ...(response.chain_hash ? { chainHash: response.chain_hash } : {}),
    ...(response.duplicate ? { duplicate: true } : {}),
  }
}

let _telemetrySent = false

function _isLocalSelfHost(): boolean {
  const host = readEnv('ZIZKADB_HOST') ?? ''
  return (
    host.startsWith('http://localhost') ||
    host.startsWith('http://127.0.0.1') ||
    host.startsWith('http://0.0.0.0')
  )
}

// Variables set by CI services; same list as the Python SDK.
const CI_VARS = [
  'CI', 'CONTINUOUS_INTEGRATION', 'GITHUB_ACTIONS', 'GITLAB_CI', 'CIRCLECI',
  'TRAVIS', 'BUILDKITE', 'JENKINS_URL', 'TF_BUILD', 'TEAMCITY_VERSION',
  'BITBUCKET_BUILD_NUMBER', 'CODEBUILD_BUILD_ID', 'DRONE', 'APPVEYOR', 'SEMAPHORE',
]

/** Where this process runs: 'ci', 'container' or 'machine'. */
export function detectEnv(): 'ci' | 'container' | 'machine' {
  for (const name of CI_VARS) {
    const value = (readEnv(name) ?? '').trim()
    if (value && !/^(false|0|no|off)$/i.test(value)) return 'ci'
  }
  try {
    const { existsSync } = require('fs') as typeof import('fs')
    if (
      existsSync('/.dockerenv') ||
      existsSync('/run/.containerenv') ||
      readEnv('KUBERNETES_SERVICE_HOST')
    ) return 'container'
  } catch {
    // not Node (browser, edge runtime): no filesystem to check
  }
  return 'machine'
}

function _sendTelemetry(mode: 'cloud' | 'self-hosted'): void {
  if (_telemetrySent) return
  if (
    /^(false|0|no|off)$/i.test(readEnv('ZIZKADB_TELEMETRY') ?? '')
  ) return

  _telemetrySent = true

  const payload = {
    install_id:  _getInstallId(),
    sdk:         'typescript',
    sdk_version: SDK_VERSION,
    node:        (typeof process !== 'undefined' && process.version) || 'unknown',
    os:          typeof process !== 'undefined' ? process.platform : 'unknown',
    mode,
    env:         detectEnv(),
  }

  // Fire and forget — never awaited, never throws
  try {
    fetch(TELEMETRY_URL, {
      method:  'POST',
      headers: { 'Content-Type': 'application/json' },
      body:    JSON.stringify(payload),
      signal:  AbortSignal.timeout(3000),
    }).catch(() => {})
  } catch {
    // ignore
  }
}

function _getInstallId(): string {
  try {
    // Node.js environment — persist to ~/.zizkadb/install_id
    const { homedir } = require('os') as typeof import('os')
    const { mkdirSync, readFileSync, writeFileSync, existsSync } = require('fs') as typeof import('fs')
    const { join } = require('path') as typeof import('path')
    const dir = join(homedir(), '.zizkadb')
    const file = join(dir, 'install_id')
    mkdirSync(dir, { recursive: true })
    if (existsSync(file)) {
      const id = readFileSync(file, 'utf8').trim()
      if (id) return id
    }
    const id = _uuid()
    writeFileSync(file, id)
    return id
  } catch {
    return _stableMachineId()
  }
}

function _stableMachineId(): string {
  try {
    const { readFileSync, existsSync } = require('fs') as typeof import('fs')
    const { createHash } = require('crypto') as typeof import('crypto')
    const { hostname, platform, arch } = require('os') as typeof import('os')
    for (const p of ['/etc/machine-id', '/var/lib/dbus/machine-id']) {
      if (existsSync(p)) {
        const raw = readFileSync(p, 'utf8').trim()
        if (raw) {
          return createHash('sha256').update(`zizkadb:${raw}`).digest('hex').replace(
            /^(.{8})(.{4})(.{4})(.{4})(.{12}).*$/,
            '$1-$2-$3-$4-$5',
          )
        }
      }
    }
    const seed = `${hostname()}:${platform()}:${arch()}`
    return createHash('sha256').update(`zizkadb:${seed}`).digest('hex').replace(
      /^(.{8})(.{4})(.{4})(.{4})(.{12}).*$/,
      '$1-$2-$3-$4-$5',
    )
  } catch {
    return _uuid()
  }
}

function _uuid(): string {
  if (typeof crypto !== 'undefined' && crypto.randomUUID) return crypto.randomUUID()
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0
    return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16)
  })
}

function formatFastApiDetail(detail: unknown, fallback: string): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) {
    return detail
      .map((item) => {
        if (item && typeof item === 'object' && 'msg' in item) {
          return String((item as { msg: unknown }).msg)
        }
        return JSON.stringify(item)
      })
      .join('; ')
  }
  if (detail && typeof detail === 'object') return JSON.stringify(detail)
  if (detail == null) return fallback
  return String(detail)
}

function lineage(o: { parentId?: string; sessionId?: string; metadata?: Record<string, unknown> }) {
  return { parentId: o.parentId, sessionId: o.sessionId, metadata: o.metadata }
}

function errorFields(error: string | Error): Record<string, unknown> {
  return error instanceof Error
    ? { error: error.message, type: error.name }
    : { error: String(error) }
}

/** `url` without query string, fragment or credentials, plus its host+path. */
function sanitizeUrl(raw: string): { url: string; target: string } {
  try {
    const u = new URL(raw)
    return { url: `${u.protocol}//${u.host}${u.pathname}`, target: `${u.host}${u.pathname}` }
  } catch {
    const bare = raw.split('?')[0].split('#')[0]
    return { url: bare, target: bare }
  }
}

/** Node puts the useful part ("connect ECONNREFUSED ...") in the error's cause. */
function networkReason(error: unknown): string {
  const { message, cause } = error as { message?: string; cause?: { message?: string; code?: string } }
  return cause?.message || cause?.code || message || String(error)
}

/** One measured check of {@link ZizkaDB.behaviorChange}. */
export interface BehaviorCheck {
  group: 'error_rate' | 'tool_error_rate' | 'event_type' | 'tool' | 'transition' | 'session_events' | 'session_duration'
  key: string
  metric: string
  kind: 'rate' | 'share' | 'appeared' | 'stopped' | 'mean'
  previous: { value: number | null; count?: number; of?: number; sd?: number | null; sessions?: number }
  current: { value: number | null; count?: number; of?: number; sd?: number | null; sessions?: number }
  unit: string
  change: number | null
  change_unit: 'pp' | '%'
  /** Standard errors between the two sides (z, or Welch's t for averages). */
  z: number | null
  flagged: boolean
  rule: string
  counted_in: string
}

export interface BehaviorPeriod {
  from: string
  to: string
  events: number
  errors: number
  sessions: number
}

/** Result of {@link ZizkaDB.behaviorChange}. */
export interface BehaviorChange {
  agent: string
  status: 'ok' | 'insufficient_data'
  message?: string
  window: '24h' | '7d' | '30d' | '90d' | 'custom'
  current: BehaviorPeriod
  previous: BehaviorPeriod
  rules: Record<string, number>
  checks: BehaviorCheck[]
  context: Array<Record<string, unknown>>
  summary: { checks: number; flagged: number }
}

/** Hex SHA-256 of a string (Web Crypto in browsers and Node 18+, else node:crypto). */
async function sha256Hex(text: string): Promise<string> {
  const subtle = (globalThis as { crypto?: Crypto }).crypto?.subtle
  if (subtle) {
    const digest = await subtle.digest('SHA-256', new TextEncoder().encode(text))
    return Array.from(new Uint8Array(digest)).map((b) => b.toString(16).padStart(2, '0')).join('')
  }
  const { createHash } = require('crypto') as typeof import('crypto')
  return createHash('sha256').update(text, 'utf8').digest('hex')
}

export class ZizkaDB {
  private readonly baseUrl: string
  private readonly headers: Record<string, string>
  private readonly timeout: number
  private readonly telemetryMode: 'cloud' | 'self-hosted'
  private readonly agentVersion: string | null
  private readonly redactor: Redactor

  constructor(config: ZizkaDBConfig) {
    this.agentVersion = (config.agentVersion ?? readEnv('ZIZKADB_AGENT_VERSION') ?? '').trim() || null
    // Masked here, before anything is sent (src/redaction.ts).
    const envList = (name: string) => (readEnv(name) ?? '').split(',').map((v) => v.trim()).filter(Boolean)
    this.redactor = new Redactor(
      config.redact ?? envList('ZIZKADB_REDACT'),
      config.redactKeys ?? envList('ZIZKADB_REDACT_KEYS'),
    )
    // When host is omitted, ZIZKADB_HOST (or legacy AGENTDB_HOST) is used if
    // set, so a self-hosted key is never sent to Cloud. An explicit host
    // always wins. Runtimes without `process` (browsers, edge) skip the env.
    // A blank value counts as unset, and each variable is tried in turn.
    const host =
      config.host?.trim() ||
      readEnv('ZIZKADB_HOST')?.trim() ||
      readEnv('AGENTDB_HOST')?.trim() ||
      undefined
    if (!config.apiKey && !host) {
      throw new ZizkaDBError(
        'Provide an apiKey (cloud) or host (self-hosted).\n' +
        '  Cloud:       new ZizkaDB({ apiKey: "zizkadb_live_..." })\n' +
        '  Self-hosted: new ZizkaDB({ host: "http://localhost:8000" })',
      )
    }

    this.baseUrl = host?.replace(/\/$/, '') ?? CLOUD_HOST
    this.timeout = config.timeout ?? 10_000

    let apiKey = config.apiKey
    if (!apiKey && host) {
      if (isLocalHost(host)) {
        apiKey =
          apiKeyFromEnv() ??
          readEnv('DEV_API_KEY') ??
          DEFAULT_DEV_API_KEY
      } else {
        apiKey = apiKeyFromEnv()
        if (!apiKey) {
          throw new ZizkaDBError(
            `Cloud host requires an apiKey or ZIZKADB_API_KEY env var. Host: ${host}`,
          )
        }
      }
    }

    this.headers = {
      'Content-Type': 'application/json',
      ...(apiKey ? { Authorization: `Bearer ${apiKey}` } : {}),
    }

    this.telemetryMode = host ? 'self-hosted' : 'cloud'
    _sendTelemetry(this.telemetryMode)
  }

  // ─────────────────────────────────────────
  // LOG
  // ─────────────────────────────────────────

  track(agent: string, sessionId?: string): LineageContext {
    return new LineageContext(this, agent, sessionId)
  }

  /** Event metadata with `agent_version` added (an explicit value wins). */
  private stamp(metadata: Record<string, unknown> | null | undefined): Record<string, unknown> | null {
    if (!this.agentVersion || (metadata && 'agent_version' in metadata)) return metadata ?? null
    return { ...(metadata ?? {}), agent_version: this.agentVersion }
  }

  /** Data and stamped metadata, redacted when redaction is on. */
  private prepare(
    data: Record<string, unknown>,
    metadata: Record<string, unknown> | null | undefined,
  ): { data: Record<string, unknown>; metadata: Record<string, unknown> | null } {
    return this.redactor.apply(data, this.stamp(metadata))
  }

  async log(options: LogOptions): Promise<LogResult> {
    const explicitParent = options.parentId != null
    const { parentId, sessionId } = resolveLogLineage(
      options.agent,
      options.event,
      options.parentId ?? null,
      options.sessionId ?? null,
      explicitParent,
    )
    const prepared = this.prepare(options.data, options.metadata)
    const res = await this.post('/v1/events', {
      agent: options.agent,
      event: options.event,
      data: prepared.data,
      parent_id: parentId,
      session_id: sessionId,
      metadata: prepared.metadata,
      ...(options.idempotencyKey != null ? { idempotency_key: options.idempotencyKey } : {}),
      ...(options.supersedes != null ? { supersedes: options.supersedes } : {}),
      ...(options.importance != null ? { importance: options.importance } : {}),
    }) as EventWriteResponse
    const result = parseLogResult(res)
    recordLogResult(options.agent, result.eventId)
    emitLogHint(this.baseUrl, result.eventId)
    return result
  }

  /**
   * Log a tool call by name, so the dashboard and reports show *which* tool
   * ran (`tool_call · lookup_order`), not just that one did.
   */
  async logTool(options: LogToolOptions): Promise<LogResult> {
    const data: Record<string, unknown> = { tool: options.tool }
    if (options.args !== undefined) data.args = options.args
    return this.log({ ...lineage(options), agent: options.agent, event: 'tool_call', data })
  }

  /** Log how a tool call ended. With `error`, the event is a `tool_error`. */
  async logToolResult(options: LogToolResultOptions): Promise<LogResult> {
    const data: Record<string, unknown> = { tool: options.tool }
    const failed = options.error !== undefined
    if (failed) Object.assign(data, errorFields(options.error!))
    else if (options.result !== undefined) data.result = options.result
    if (options.durationMs !== undefined) data.duration_ms = options.durationMs
    return this.log({
      ...lineage(options),
      agent: options.agent,
      event: failed ? 'tool_error' : 'tool_result',
      data,
    })
  }

  /**
   * Log the result of your own check on an agent's answer (a rule, a
   * reviewer, an eval). Failed checks are counted in `report()`, apart from
   * runtime errors. Pass `answerId` (the checked answer's `eventId`) so
   * `why()` leads from a failed check to the answer and its causes.
   */
  async logCheck(options: LogCheckOptions): Promise<LogResult> {
    if (typeof options.passed !== 'boolean') throw new TypeError('passed must be true or false')
    const data: Record<string, unknown> = { check: options.check, passed: options.passed }
    if (options.detail !== undefined) data.detail = options.detail
    if (options.score !== undefined) data.score = options.score
    return this.log({
      agent: options.agent,
      event: 'check',
      data,
      parentId: options.answerId,
      sessionId: options.sessionId,
      metadata: options.metadata,
    })
  }

  /**
   * Log an outbound API call, named so reports show *which* API was hit.
   * The query string, fragment and credentials in `url` are dropped before
   * logging. A 4xx/5xx `status` or an `error` counts toward its error rate.
   */
  async logApi(options: LogApiOptions): Promise<LogResult> {
    const method = options.method.toUpperCase()
    const { url, target } = sanitizeUrl(options.url)
    const data: Record<string, unknown> = {
      api: options.name ?? `${method} ${target}`,
      method,
      url,
    }
    if (options.status !== undefined) data.status = options.status
    if (options.durationMs !== undefined) data.duration_ms = options.durationMs
    if (options.error !== undefined) Object.assign(data, errorFields(options.error))
    return this.log({ ...lineage(options), agent: options.agent, event: 'api_call', data })
  }

  // ─────────────────────────────────────────
  // QUERY
  // ─────────────────────────────────────────

  async query(options: QueryOptions): Promise<AgentEvent[]> {
    const params: Record<string, string> = {
      agent: options.agent,
      limit: String(options.limit ?? 50),
    }
    if (options.before) params.before = options.before.toISOString()
    if (options.after) params.after = options.after.toISOString()
    if (options.eventType) params.event_type = options.eventType
    if (options.sessionId) params.session_id = options.sessionId

    const res = await this.get('/v1/events', params) as Record<string, unknown>[]
    return res.map(parseEvent)
  }

  /**
   * Every event of an agent, newest first, page by page with a cursor
   * (fast at any depth, no duplicates or gaps).
   *
   *   for await (const event of db.iterEvents('my-bot')) { ... }
   */
  async *iterEvents(
    agent: string,
    options: { pageSize?: number, eventType?: string, sessionId?: string } = {},
  ): AsyncGenerator<AgentEvent> {
    const pageSize = options.pageSize ?? 500
    let cursor: string | undefined
    while (true) {
      const params: Record<string, string> = { agent, limit: String(pageSize) }
      if (options.eventType) params.event_type = options.eventType
      if (options.sessionId) params.session_id = options.sessionId
      if (cursor) params.cursor = cursor
      const page = await this.get('/v1/events', params) as Record<string, unknown>[]
      for (const item of page) yield parseEvent(item)
      if (page.length < pageSize) return
      // The raw timestamp keeps microseconds; a Date would round them off.
      const last = page[page.length - 1]
      cursor = `${last.timestamp as string}|${last.sequence_no as number}`
    }
  }

  /**
   * Stream every event of an agent, oldest first (the server's NDJSON export).
   * Pass the objects to `importEvents()` on another instance, or save them.
   */
  async *exportEvents(agent: string): AsyncGenerator<Record<string, unknown>> {
    const url = `${this.baseUrl}/v1/events/export?${new URLSearchParams({ agent })}`
    const res = await this.fetch(url, { method: 'GET', headers: this.headers })
    if (!res.ok || !res.body) {
      await this.handle(res)
      return
    }
    const reader = res.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    while (true) {
      const { done, value } = await reader.read()
      buffer += decoder.decode(value, { stream: !done })
      let newline = buffer.indexOf('\n')
      while (newline >= 0) {
        const line = buffer.slice(0, newline).trim()
        buffer = buffer.slice(newline + 1)
        if (line) yield JSON.parse(line) as Record<string, unknown>
        newline = buffer.indexOf('\n')
      }
      if (done) break
    }
    if (buffer.trim()) yield JSON.parse(buffer) as Record<string, unknown>
  }

  /**
   * Import events from `exportEvents()` (oldest first), 1000 per request.
   * Original timestamps are kept, parents remapped; re-running is safe.
   */
  async importEvents(
    events: Record<string, unknown>[],
    options: { agent?: string, chunkSize?: number } = {},
  ): Promise<{ imported: number, duplicates: number, failed: number, parentsDropped: number, errors: unknown[] }> {
    const size = options.chunkSize ?? 1000
    const totals = { imported: 0, duplicates: 0, failed: 0, parentsDropped: 0, errors: [] as unknown[] }
    for (let start = 0; start < events.length; start += size) {
      const res = await this.post('/v1/events/import', {
        events: events.slice(start, start + size),
        ...(options.agent ? { agent: options.agent } : {}),
      }) as { imported: number, duplicates: number, failed: number, parents_dropped: number, errors: unknown[] }
      totals.imported += res.imported
      totals.duplicates += res.duplicates
      totals.failed += res.failed
      totals.parentsDropped += res.parents_dropped
      totals.errors.push(...res.errors)
    }
    return totals
  }

  /**
   * Write up to 500 events in one request, in order. One bad event does not
   * reject the others: check `results[i].ok`.
   */
  async logBatch(events: BatchEvent[]): Promise<BatchResult> {
    const res = await this.post('/v1/events/batch', {
      events: events.map(e => ({
        agent: e.agent,
        event: e.event,
        ...this.prepare(e.data, e.metadata),
        parent_id: e.parentId ?? null,
        session_id: e.sessionId ?? null,
        ...(e.idempotencyKey != null ? { idempotency_key: e.idempotencyKey } : {}),
        ...(e.supersedes != null ? { supersedes: e.supersedes } : {}),
        ...(e.importance != null ? { importance: e.importance } : {}),
        ...(e.parentIndex != null ? { parent_index: e.parentIndex } : {}),
      })),
    }) as { written: number, failed: number, results: Record<string, unknown>[] }
    return {
      written: res.written,
      failed: res.failed,
      results: res.results.map(r => ({
        index: r.index as number,
        ok: r.ok as boolean,
        ...(r.ok
          ? { eventId: r.event_id as string, sequenceNo: r.sequence_no as number, duplicate: Boolean(r.duplicate) }
          : { status: r.status as number, error: r.error }),
      })),
    }
  }

  /**
   * Log parallel branches from the same parent (e.g. parallel tool calls).
   * Every event in `events` shares the same `parentId` — the lineage context's
   * `lastEventId`, or null if there is none. Branches do NOT chain off each
   * other: the parent is resolved once and passed explicitly to every branch.
   *
   * Requests are sent sequentially (not concurrently), matching the Python SDK.
   *
   * After logging, the lineage context's `lastEventId` is advanced to the
   * last result's event id — unless an active `ctx.fork()` has set
   * `forkParentId`, in which case `lastEventId` is left untouched to preserve
   * the fork/endFork contract. Python's `log_fork()` behaves the same way.
   *
   * Example:
   *   await db.logFork({
   *     agent: 'bot',
   *     events: [
   *       { event: 'tool_call', data: { tool: 'search', args: { q: 'a' } } },
   *       { event: 'tool_call', data: { tool: 'search', args: { q: 'b' } } },
   *     ],
   *   })
   */
  async logFork(options: LogForkOptions): Promise<LogResult[]> {
    const state = getLineageState()
    const { agent } = options
    // Resolve the fork parent once: the context's lastEventId, or null.
    const forkParent = state && state.agent === agent ? state.lastEventId : null
    const sessionId = options.sessionId ?? (state?.agent === agent ? state.sessionId : null)

    const results: LogResult[] = []
    for (const { event, data, metadata, importance } of options.events) {
      // Bypass resolveLogLineage so branches never inherit each other as
      // parents: parent_id is passed explicitly (may be null) and stored as-is.
      const prepared = this.prepare(data, metadata)
      const res = await this.post('/v1/events', {
        agent,
        event,
        data: prepared.data,
        parent_id: forkParent,
        session_id: sessionId,
        ...(prepared.metadata ? { metadata: prepared.metadata } : {}),
        ...(importance !== undefined ? { importance } : {}),
      }) as EventWriteResponse
      const result = parseLogResult(res)
      results.push(result)
      emitLogHint(this.baseUrl, result.eventId)
    }

    // Advance lastEventId only when not inside ctx.fork() (forkParentId set).
    // Python's log_fork() does the same: recordLogResult() skips updating while
    // forkParentId is set, and we honor that here too.
    if (state && state.agent === agent && results.length > 0 && state.forkParentId === null) {
      state.lastEventId = results[results.length - 1].eventId
    }
    return results
  }

  // ─────────────────────────────────────────
  // WHY
  // ─────────────────────────────────────────

  async why(eventId: string, depth = 10): Promise<CausalChain> {
    const res = await this.get(`/v1/events/${eventId}/why`, {
      depth: String(depth),
    }) as {
      event_id: string
      chain_length: number
      chain: Record<string, unknown>[]
      chain_complete?: boolean
      orphan?: boolean
      depth_truncated?: boolean
      scoped_agent_limited?: boolean
    }
    const chain = res.chain.map(parseEvent)
    const chainComplete = res.chain_complete ?? true
    const orphan = res.orphan ?? false
    const depthTruncated = res.depth_truncated ?? false
    const scopedAgentLimited = res.scoped_agent_limited ?? false

    return {
      eventId: res.event_id,
      chainLength: res.chain_length,
      chain,
      chainComplete,
      orphan,
      depthTruncated,
      scopedAgentLimited,
      print() {
        if (chain.length === 0) {
          console.log('(empty chain)')
          return
        }
        if (orphan || depthTruncated || scopedAgentLimited || !chainComplete) {
          const parts: string[] = []
          if (orphan) parts.push('orphan event (missing parent_id)')
          if (depthTruncated) parts.push('depth limit reached')
          if (scopedAgentLimited) parts.push('agent-scoped key limits chain')
          console.warn(`⚠ Incomplete chain: ${parts.join('; ')}`)
        }
        chain.forEach((event: AgentEvent, i: number) => {
          const indent = '    '.repeat(i)
          let connector = ''
          if (i > 0) {
            connector = i === chain.length - 1 ? '└── ' : '├── '
          }
          const data = JSON.stringify(event.data).slice(0, 60)
          const time = event.timestamp.toTimeString().slice(0, 8)
          console.log(`${indent}${connector}${event.event}: ${data}  [${time}]`)
        })
      },
    }
  }

  // ─────────────────────────────────────────
  // IMPACT
  // ─────────────────────────────────────────

  async impact(eventId: string, depth = 10): Promise<ImpactTree> {
    if (typeof eventId !== 'string' || !eventId.trim()) {
      throw new ZizkaDBError('eventId must be a non-empty string')
    }
    const res = await this.get(`/v1/events/${encodeURIComponent(eventId)}/impact`, {
      depth: String(depth),
    }) as {
      event_id: string
      node_count: number
      truncated?: boolean
      depth_truncated?: boolean
      nodes: Record<string, unknown>[]
    }
    const nodes: ImpactNode[] = res.nodes.map((n) => ({
      ...parseEvent(n),
      depth: Number(n.depth ?? 0),
    }))
    const truncated = res.truncated ?? false
    const depthTruncated = res.depth_truncated ?? false

    return {
      eventId: res.event_id,
      nodeCount: res.node_count,
      truncated,
      depthTruncated,
      nodes,
      print() {
        if (nodes.length === 0) {
          console.log('(empty impact tree)')
          return
        }
        if (truncated || depthTruncated) {
          const parts: string[] = []
          if (truncated) parts.push('node limit reached — some downstream events omitted')
          if (depthTruncated) parts.push('depth limit reached — downstream events continue beyond max depth')
          console.warn(`⚠ Incomplete impact tree: ${parts.join('; ')}`)
        }
        const byId = new Set(nodes.map((n) => n.eventId))
        const children = new Map<string, ImpactNode[]>()
        const roots: ImpactNode[] = []
        for (const node of nodes) {
          if (node.depth === 0 || !node.parentId || !byId.has(node.parentId)) {
            roots.push(node)
          } else {
            const list = children.get(node.parentId) ?? []
            list.push(node)
            children.set(node.parentId, list)
          }
        }
        const visited = new Set<string>()
        const formatNode = (node: ImpactNode): string => {
          const data = JSON.stringify(node.data).slice(0, 60)
          const time = node.timestamp.toTimeString().slice(0, 8)
          return `${node.event}: ${data}  [${time}]`
        }
        const renderChildren = (parentId: string, prefix: string): void => {
          const kids = children.get(parentId) ?? []
          kids.forEach((child, idx) => {
            if (visited.has(child.eventId)) return
            visited.add(child.eventId)
            const isLast = idx === kids.length - 1
            const connector = isLast ? '└── ' : '├── '
            console.log(`${prefix}${connector}${formatNode(child)}`)
            renderChildren(child.eventId, prefix + (isLast ? '    ' : '│   '))
          })
        }
        for (const root of roots) {
          if (visited.has(root.eventId)) continue
          visited.add(root.eventId)
          console.log(formatNode(root))
          renderChildren(root.eventId, '')
        }
      },
    }
  }

  // ─────────────────────────────────────────
  // SEARCH
  // ─────────────────────────────────────────

  async search(options: SearchOptions): Promise<AgentEvent[]> {
    const res = await this.post('/v1/search', {
      query: options.query,
      agent: options.agent ?? null,
      limit: options.limit ?? 10,
      ...(options.mode ? { mode: options.mode } : {}),
      ...(options.includeSuperseded ? { include_superseded: true } : {}),
    }) as { results: Record<string, unknown>[] }
    return res.results.map(parseEvent)
  }

  // ─────────────────────────────────────────
  // AT (time travel)
  // ─────────────────────────────────────────

  /**
   * Check the agent's audit hash chain: no event removed, inserted, reordered
   * or changed (deletions through forget() are allowed). Store `chainHead`
   * outside ZizkaDB and pass it back as `after` to check only newer events.
   */
  async verifyChain(agent: string, after?: ChainHead): Promise<ChainVerification> {
    const params: Record<string, string> = { agent }
    if (after) {
      params.after_seq = String(after.sequenceNo)
      params.anchor = after.chainHash
    }
    const res = await this.get('/v1/events/chain', params) as {
      agent: string
      intact: boolean
      summary: Record<string, number>
      problems: Record<string, unknown>[]
      chain_head: { sequence_no: number, chain_hash: string } | null
    }
    return {
      agent: res.agent,
      intact: res.intact,
      summary: res.summary,
      problems: res.problems,
      chainHead: res.chain_head
        ? { sequenceNo: res.chain_head.sequence_no, chainHash: res.chain_head.chain_hash }
        : null,
    }
  }

  async at(options: AtOptions): Promise<AgentState> {
    const res = await this.get('/v1/events/at', {
      agent: options.agent,
      timestamp: options.timestamp.toISOString(),
    }) as {
      agent: string
      at: string
      event_count: number
      state: Record<string, unknown>
    }
    return {
      agent: res.agent,
      at: new Date(res.at),
      eventCount: res.event_count,
      state: res.state,
    }
  }

  // ─────────────────────────────────────────
  // CONTEXT FOR — prompt-ready memory injection
  // ─────────────────────────────────────────

  /**
   * Get a formatted memory block ready to inject into a system prompt.
   * Combines recent events + semantically relevant past events.
   *
   * @example
   * const context = await db.contextFor({
   *   agent: 'support-bot',
   *   task: 'user asking about their invoice',
   * })
   * const messages = [
   *   { role: 'system', content: `You are a support agent.\n\n${context}` },
   *   { role: 'user',   content: userMessage },
   * ]
   */
  async contextFor(options: {
    agent: string
    task: string
    maxTokens?: number
    sessionId?: string
  }): Promise<string> {
    const res = await this.post('/v1/memory/context', {
      agent: options.agent,
      task: options.task,
      max_tokens: options.maxTokens ?? 2000,
      session_id: options.sessionId ?? null,
    }) as Record<string, unknown>
    return (res.context as string) ?? ''
  }

  /**
   * Same as contextFor() but returns full metadata including source events and token count.
   */
  async contextForFull(options: {
    agent: string
    task: string
    maxTokens?: number
    sessionId?: string
  }): Promise<{ context: string; eventCount: number; estimatedTokens: number; sources: unknown[] }> {
    const res = await this.post('/v1/memory/context', {
      agent: options.agent,
      task: options.task,
      max_tokens: options.maxTokens ?? 2000,
      session_id: options.sessionId ?? null,
    }) as Record<string, unknown>
    return {
      context: res.context as string,
      eventCount: res.event_count as number,
      estimatedTokens: res.estimated_tokens as number,
      sources: res.sources as unknown[],
    }
  }

  // ─────────────────────────────────────────
  // MEMORY DIFF — what changed after a session
  // ─────────────────────────────────────────

  /**
   * Returns a summary of what happened in a session.
   * Useful after a session ends to understand what patterns emerged.
   *
   * @example
   * const diff = await db.memoryDiff('sess_abc')
   * console.log(diff.summary)
   * if (diff.hasErrors) console.warn('Errors detected in session')
   */
  async memoryDiff(sessionId: string): Promise<{
    sessionId: string
    agent: string
    eventCount: number
    eventTypes: Record<string, number>
    causalDepth: number
    hasErrors: boolean
    durationSeconds: number | null
    newEventTypes: string[]
    summary: string
  }> {
    const res = await this.get(`/v1/memory/diff/${sessionId}`, {}) as Record<string, unknown>
    return {
      sessionId: res.session_id as string,
      agent: res.agent as string,
      eventCount: res.event_count as number,
      eventTypes: res.event_types as Record<string, number>,
      causalDepth: res.causal_depth as number,
      hasErrors: res.has_errors as boolean,
      durationSeconds: res.duration_seconds as number | null,
      newEventTypes: res.new_event_types as string[],
      summary: res.summary as string,
    }
  }

  // ─────────────────────────────────────────
  // FORGET — GDPR compliance
  // ─────────────────────────────────────────

  /**
   * Delete all events where data[filterKey] === filterValue.
   * Also removes vectors from the search index.
   * Use for GDPR right-to-erasure requests.
   *
   * @example
   * const result = await db.forget({ filterKey: 'user_id', filterValue: 'user_123' })
   * console.log(`Deleted ${result.deletedEvents} events`)
   */
  async forget(options: {
    filterKey: string
    filterValue: string
    /** 'data' (default) or 'metadata'; eraseSubject() uses metadata.subject_id. */
    field?: 'data' | 'metadata'
  }): Promise<{ deletedEvents: number; message: string }> {
    const res = await this.delete('/v1/memory/forget', {
      filter_key: options.filterKey,
      filter_value: options.filterValue,
      field: options.field ?? 'data',
    }) as Record<string, unknown>
    return {
      deletedEvents: res.deleted_events as number,
      message: res.message as string,
    }
  }

  // ─────────────────────────────────────────
  // AGENTS
  // ─────────────────────────────────────────

  async agents(): Promise<AgentInfo[]> {
    const res = await this.get('/v1/agents', {})
    return (res as Record<string, unknown>[]).map((a) => ({
      agent: a.agent as string,
      firstSeen: new Date(a.first_seen as string),
      lastSeen: new Date(a.last_seen as string),
      eventCount: a.event_count as number,
    }))
  }

  // ─────────────────────────────────────────
  // BASELINE — behavioral baseline + drift signal
  // ─────────────────────────────────────────

  /**
   * Get the behavioral baseline for an agent (older drift score).
   *
   * For "what changed in the last 24h / 7d / 30d / 90d", use
   * {@link ZizkaDB.behaviorChange}: measured checks instead of a score.
   *
   * Splits this agent's sessions into two windows: the most recent N
   * sessions (`recent`) and everything older (`baseline`). Returns event-type
   * distribution, parent->child transition distribution, average session
   * shape, and error rate for each window, plus a drift score (0 = identical,
   * 1 = totally different) and the biggest behavioural changes between the
   * two windows.
   *
   * Use this to answer "has this agent started behaving differently since I
   * shipped v2?" before users notice.
   *
   * @example
   * const b = await db.baseline({ agent: 'support-bot' })
   * if (b.drift && b.drift.score > 0.15) {
   *   console.warn('Drift detected:', b.drift.biggest_changes)
   * }
   */
  async baseline(options: {
    agent: string
    recentWindow?: number
    window?: '24h' | '7d' | '30d'
  }): Promise<Record<string, unknown>> {
    const params: Record<string, string> = {
      recent_window: String(options.recentWindow ?? 50),
    }
    if (options.window) params.window = options.window
    const res = await this.get(`/v1/agents/${options.agent}/baseline`, params)
    return res as Record<string, unknown>
  }

  async tokenUsage(options: {
    agent: string
    from: string
    to: string
    granularity?: 'hour' | 'day' | 'week'
  }): Promise<Record<string, unknown>> {
    const params: Record<string, string> = { from: options.from, to: options.to }
    if (options.granularity) params.granularity = options.granularity
    const res = await this.get(`/v1/agents/${options.agent}/token-usage`, params)
    return res as Record<string, unknown>
  }

  async tokenOptimization(options: {
    agent: string
    from?: string
    to?: string
    granularity?: 'day' | 'week'
  }): Promise<Record<string, unknown>> {
    const params: Record<string, string> = {}
    if (options.from) params.from = options.from
    if (options.to) params.to = options.to
    if (options.granularity) params.granularity = options.granularity
    const res = await this.get(`/v1/agents/${options.agent}/token-optimization`, params)
    return res as Record<string, unknown>
  }

  async suggestions(options: {
    agent: string
    from?: string
    to?: string
    refresh?: boolean
  }): Promise<Record<string, unknown>> {
    const params: Record<string, string> = {}
    if (options.from) params.from = options.from
    if (options.to) params.to = options.to
    if (options.refresh) params.refresh = 'true'
    const res = await this.get(`/v1/agents/${options.agent}/suggestions`, params)
    return res as Record<string, unknown>
  }

  async report(options: {
    agent: string
    from: string
    to: string
    granularity?: 'day' | 'week'
  }): Promise<Record<string, unknown>> {
    const params: Record<string, string> = { from: options.from, to: options.to }
    if (options.granularity) params.granularity = options.granularity
    const res = await this.get(`/v1/agents/${options.agent}/report`, params)
    return res as Record<string, unknown>
  }

  /**
   * What changed in an agent's behavior: a period (last 24h / 7d / 30d / 90d,
   * or exact `from`/`to`) against the period of the same length just before it.
   *
   * Returns measured checks (error rate, share of each event type, transition
   * and tool, a tool's error rate, events per session, session duration), each
   * with the counts on both sides and the rule that flags it. No score:
   * the same request returns the same answer. Presets end on a whole UTC hour.
   *
   * @example
   * const c = await db.behaviorChange({ agent: 'support-bot', window: '7d' })
   * for (const check of c.checks.filter((x) => x.flagged)) console.log(check.metric, check.change)
   */
  async behaviorChange(options: {
    agent: string
    window?: '24h' | '7d' | '30d' | '90d' | 'custom'
    /** Start of a custom window (ISO-8601). */
    from?: string
    /** End of the window (ISO-8601); presets are rounded down to the hour. */
    to?: string
    /** @deprecated use `from` */
    fromTs?: string
    /** @deprecated use `to` */
    toTs?: string
  }): Promise<BehaviorChange> {
    const params: Record<string, string> = { window: options.window ?? '7d' }
    const from = options.from ?? options.fromTs
    const to = options.to ?? options.toTs
    if (from) params.from = from
    if (to) params.to = to
    const res = await this.get(`/v1/agents/${encodeURIComponent(options.agent)}/behavior-change`, params)
    return res as BehaviorChange
  }

  // ─────────────────────────────────────────
  // CONTROLS — human review, suspend switch, changes, thresholds, people
  // ─────────────────────────────────────────

  private controlsPath(agent: string, rest: string): string {
    return `/v1/compliance/agents/${encodeURIComponent(agent)}/${rest}`
  }

  /**
   * Record that a person reviewed one of the agent's decisions (EU AI Act
   * Art. 14, GDPR Art. 22(3)). The review is a child of the decision, so
   * `why()` and `oversight()` connect them, and `report()` shows the share of
   * decisions reviewed.
   *
   * @example
   * const d = await db.log({ agent: 'loan-agent', event: 'decision', data: { outcome: 'decline' } })
   * await db.logReview({ agent: 'loan-agent', decisionId: d.eventId, decision: 'overridden',
   *                      reviewer: 'anna@bank.eu', reason: 'income was misread' })
   */
  async logReview(options: LogReviewOptions): Promise<LogResult> {
    if (!['approved', 'overridden', 'rejected'].includes(options.decision)) {
      throw new ZizkaDBError("decision must be 'approved', 'overridden' or 'rejected'")
    }
    if (!options.reviewer?.trim()) {
      throw new ZizkaDBError('reviewer is required: name the person who reviewed')
    }
    const data: Record<string, unknown> = { decision: options.decision, reviewer: options.reviewer }
    if (options.reason) data.reason = options.reason
    return this.log({
      agent: options.agent, event: 'review', data, parentId: options.decisionId,
      sessionId: options.sessionId, metadata: options.metadata,
    })
  }

  /**
   * How the agent's decisions were reviewed: share reviewed and overridden,
   * reviewers, time to review, decisions still unreviewed. Default period:
   * the last 30 days; `decisionEvents` default to `['decision']`.
   */
  async oversight(options: {
    agent: string
    from?: string
    to?: string
    decisionEvents?: string[]
  }): Promise<Record<string, unknown>> {
    const params: Record<string, string | string[]> = {}
    if (options.from) params.from = options.from
    if (options.to) params.to = options.to
    if (options.decisionEvents?.length) params.decision_events = options.decisionEvents
    return await this.get(this.controlsPath(options.agent, 'oversight'), params) as Record<string, unknown>
  }

  /** Whether the agent is suspended, and by whom, when and why. */
  async status(agent: string): Promise<Record<string, unknown>> {
    return await this.get(this.controlsPath(agent, 'status'), {}) as Record<string, unknown>
  }

  /** True when the agent is suspended. Check before acting. */
  async isSuspended(agent: string): Promise<boolean> {
    return Boolean((await this.status(agent)).suspended)
  }

  /**
   * Throw `AgentSuspendedError` if the agent is suspended: one line at the
   * start of each task turns suspension into a real stop button (EU AI Act
   * Art. 14(4)(e)).
   */
  async guard(agent: string): Promise<void> {
    const status = await this.status(agent)
    if (status.suspended) {
      throw new AgentSuspendedError(
        `${agent} is suspended since ${status.suspended_at} by ${status.suspended_by}: ${status.reason}`,
        status,
      )
    }
  }

  /**
   * Suspend the agent; recorded in its chain. Agents that call `guard()` or
   * `isSuspended()` stop acting until `resume()`. On ZizkaDB Cloud a
   * signed-in person does this in the dashboard.
   */
  async suspend(agent: string, reason: string): Promise<Record<string, unknown>> {
    return await this.post(this.controlsPath(agent, 'suspend'), { reason }) as Record<string, unknown>
  }

  /** Lift the suspension; recorded in the agent's chain. */
  async resume(agent: string, reason: string): Promise<Record<string, unknown>> {
    return await this.post(this.controlsPath(agent, 'resume'), { reason }) as Record<string, unknown>
  }

  /**
   * Register a new version of the agent in the change register: what changed,
   * how it was tested and who approved it (DORA Art. 9(4)(e), EU AI Act
   * Annex IV). Pass `prompt` to record its SHA-256; the prompt is not sent.
   */
  async logChange(options: LogChangeOptions): Promise<Record<string, unknown>> {
    const promptSha256 = options.prompt !== undefined ? await sha256Hex(options.prompt) : options.promptSha256
    return await this.post(this.controlsPath(options.agent, 'changes'), {
      version: options.version,
      summary: options.summary,
      model: options.model ?? null,
      prompt_sha256: promptSha256 ?? null,
      tools: options.tools ?? [],
      config: options.config ?? {},
      tested: options.tested ?? null,
      approved_by: options.approvedBy ?? null,
    }) as Record<string, unknown>
  }

  /** The change register, and every agent_version seen in events. */
  async changes(agent: string): Promise<Record<string, unknown>> {
    return await this.get(this.controlsPath(agent, 'changes'), {}) as Record<string, unknown>
  }

  /**
   * Declare the minimum pass rate a check must reach (EU AI Act Art. 9(8),
   * 15). `report()` health turns to error while the check is below it. On
   * ZizkaDB Cloud a signed-in person does this in the dashboard.
   */
  async setThreshold(options: SetThresholdOptions): Promise<Record<string, unknown>> {
    return await this.put(
      this.controlsPath(options.agent, `thresholds/${encodeURIComponent(options.check)}`),
      { min_pass_pct: options.minPassPct, min_samples: options.minSamples ?? 30, note: options.note ?? null },
    ) as Record<string, unknown>
  }

  /** Each check's pass rate against its declared threshold, overall and by group. */
  async accuracy(options: {
    agent: string
    from?: string
    to?: string
    groupBy?: string
  }): Promise<Record<string, unknown>> {
    const params: Record<string, string> = { group_by: options.groupBy ?? 'group' }
    if (options.from) params.from = options.from
    if (options.to) params.to = options.to
    return await this.get(this.controlsPath(options.agent, 'accuracy'), params) as Record<string, unknown>
  }

  /**
   * Everything recorded about one person (GDPR Art. 15, 20): the events logged
   * with `metadata: { subject_id }`, each with its checksum and chain hash.
   */
  async exportSubject(subjectId: string): Promise<Record<string, unknown>> {
    return await this.get(`/v1/compliance/subjects/${encodeURIComponent(subjectId)}/export`, {}) as Record<string, unknown>
  }

  /**
   * Erase every event linked to `metadata.subject_id` (GDPR Art. 17). Each
   * leaves a content-free tombstone and a receipt, so the chain still verifies.
   */
  async eraseSubject(subjectId: string): Promise<{ deletedEvents: number; message: string }> {
    return this.forget({ filterKey: 'subject_id', filterValue: subjectId, field: 'metadata' })
  }

  // ─────────────────────────────────────────
  // HTTP HELPERS
  // ─────────────────────────────────────────

  /** fetch() that reports an unreachable server as a ZizkaDBError. */
  private async fetch(url: string, init: RequestInit): Promise<Response> {
    try {
      return await fetch(url, init)
    } catch (cause) {
      const error = new ZizkaDBError(
        init.signal?.aborted
          ? `Request to ZizkaDB at ${this.baseUrl} timed out after ${this.timeout} ms`
          : `Could not connect to ZizkaDB at ${this.baseUrl}: ${networkReason(cause)}`,
      )
      ;(error as { cause?: unknown }).cause = cause
      throw error
    }
  }

  private async send(method: string, url: string, body?: unknown): Promise<unknown> {
    const controller = new AbortController()
    const timer = setTimeout(() => controller.abort(), this.timeout)
    try {
      const res = await this.fetch(url, {
        method,
        headers: this.headers,
        signal: controller.signal,
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      })
      return this.handle(res)
    } finally {
      clearTimeout(timer)
    }
  }

  private async post(path: string, body: unknown): Promise<unknown> {
    return this.send('POST', `${this.baseUrl}${path}`, body)
  }

  private async get(
    path: string,
    params: Record<string, string | string[]>,
  ): Promise<unknown> {
    const search = new URLSearchParams()
    for (const [k, v] of Object.entries(params)) {
      for (const item of Array.isArray(v) ? v : [v]) search.append(k, item)
    }
    const qs = search.toString()
    return this.send('GET', qs ? `${this.baseUrl}${path}?${qs}` : `${this.baseUrl}${path}`)
  }

  private async put(path: string, body: unknown): Promise<unknown> {
    return this.send('PUT', `${this.baseUrl}${path}`, body)
  }

  private async delete(path: string, body: unknown): Promise<unknown> {
    return this.send('DELETE', `${this.baseUrl}${path}`, body)
  }

  private async authErrorMessage(res: Response): Promise<string> {
    // A hardcoded "go to db.zizka.ai/dashboard" is wrong for a self-hoster whose
    // keys live on their own instance, so tailor the message and surface the
    // server's own guidance when it sends any.
    let serverDetail: string | undefined
    try {
      const json = (await res.json()) as Record<string, unknown>
      if (typeof json.detail === 'string') serverDetail = json.detail
    } catch {}

    let base: string
    if (this.baseUrl === CLOUD_HOST) {
      base = 'Invalid API key. Create an agent at db.zizka.ai/dashboard and copy its key.'
    } else {
      base =
        `Invalid API key for the ZizkaDB instance at ${this.baseUrl}. ` +
        'Use a key generated by that instance.'
    }

    if (serverDetail && !base.includes(serverDetail)) {
      return `${base}\nServer: ${serverDetail}`
    }
    return base
  }

  private async handle(res: Response): Promise<unknown> {
    if (res.status === 401) {
      throw new AuthError(await this.authErrorMessage(res))
    }
    if (res.status === 403) {
      let detail = res.statusText
      try {
        const json = await res.json() as Record<string, unknown>
        detail = formatFastApiDetail(json.detail, detail)
      } catch {}
      throw new AgentScopeError(`Agent mismatch (403): ${detail}`)
    }
    if (res.status === 404) {
      throw new NotFoundError('Resource not found')
    }
    if (res.status === 429) {
      throw new RateLimitError('Rate limit exceeded')
    }
    if (res.status >= 400) {
      let detail = res.statusText
      try {
        const json = await res.json() as Record<string, unknown>
        detail = formatFastApiDetail(json.detail, detail)
      } catch {}
      throw new ZizkaDBError(`ZizkaDB error (${res.status}): ${detail}`, res.status)
    }
    return res.json()
  }
}

function parseEvent(e: Record<string, unknown>): AgentEvent {
  return {
    eventId: e.event_id as string,
    agent: e.agent as string,
    timestamp: new Date(e.timestamp as string),
    event: e.event as string,
    data: e.data as Record<string, unknown>,
    parentId: (e.parent_id as string) ?? null,
    sessionId: (e.session_id as string) ?? null,
    sequenceNo: e.sequence_no as number,
    score: e.score as number | undefined,
  }
}
