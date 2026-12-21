export interface ZizkaDBConfig {
  apiKey?: string
  host?: string
  timeout?: number
  /**
   * The prompt or config version of the agent, recorded on every event as
   * `metadata.agent_version` so an audit can tell which version did what.
   * Defaults to the ZIZKADB_AGENT_VERSION env var.
   */
  agentVersion?: string
  /**
   * Patterns masked in event data and metadata before they are sent:
   * 'email', 'phone', 'card', 'iban', 'ipv4'. Defaults to ZIZKADB_REDACT
   * (comma-separated).
   */
  redact?: Array<'email' | 'phone' | 'card' | 'iban' | 'ipv4'>
  /**
   * Field names whose values are masked at any depth (common secret names are
   * always included once redaction is on). Defaults to ZIZKADB_REDACT_KEYS.
   */
  redactKeys?: string[]
}

export interface LogOptions {
  agent: string
  event: string
  data: Record<string, unknown>
  parentId?: string
  sessionId?: string
  metadata?: Record<string, unknown>
  /** Send the same key when retrying a write: the server stores it once. */
  idempotencyKey?: string
  /** Id of an earlier fact this event replaces (it leaves context and search, not the log). */
  supersedes?: string
  /** 0..1, weights the event in contextFor() ranking. */
  importance?: number
}

interface LineageOptions {
  parentId?: string
  sessionId?: string
  metadata?: Record<string, unknown>
}

export interface LogToolOptions extends LineageOptions {
  agent: string
  /** Tool name, e.g. "lookup_order" — shown in the dashboard and reports. */
  tool: string
  args?: unknown
}

export interface LogToolResultOptions extends LineageOptions {
  agent: string
  tool: string
  result?: unknown
  /** Set for a failure: logged as `tool_error` and counted in the tool's error rate. */
  error?: string | Error
  durationMs?: number
}

export interface LogCheckOptions {
  agent: string
  /** Name of the check, e.g. "cites_source". */
  check: string
  passed: boolean
  /** eventId of the answer that was checked (logged as the parent). */
  answerId?: string
  detail?: string
  score?: number
  sessionId?: string
  metadata?: Record<string, unknown>
}

export interface LogApiOptions extends LineageOptions {
  agent: string
  method: string
  /** Query string, fragment and credentials are dropped before logging. */
  url: string
  status?: number
  /** Display name; defaults to "METHOD host/path". */
  name?: string
  durationMs?: number
  error?: string | Error
}

export interface QueryOptions {
  agent: string
  limit?: number
  before?: Date
  after?: Date
  eventType?: string
  sessionId?: string
}

export interface SearchOptions {
  query: string
  agent?: string
  limit?: number
  /** 'auto' (server default: hybrid with embeddings, keyword without), 'keyword', 'semantic' or 'hybrid'. */
  mode?: 'auto' | 'keyword' | 'semantic' | 'hybrid'
  /** Include facts that a later event superseded. */
  includeSuperseded?: boolean
}

export interface AtOptions {
  agent: string
  timestamp: Date
}

export interface AgentEvent {
  eventId: string
  agent: string
  timestamp: Date
  event: string
  data: Record<string, unknown>
  parentId: string | null
  sessionId: string | null
  sequenceNo: number
  score?: number
}

export interface LogResult {
  eventId: string
  timestamp: Date
  sequenceNo: number
  checksum: string
  indexStatus?: string
  /** Link in the agent's audit hash chain (servers from 0.5.0). */
  chainHash?: string
  /** True when an idempotency key matched an event stored earlier. */
  duplicate?: boolean
}

export interface ChainHead {
  sequenceNo: number
  chainHash: string
}

export interface ChainVerification {
  agent: string
  intact: boolean
  summary: Record<string, number>
  problems: Record<string, unknown>[]
  chainHead: ChainHead | null
}

export interface CausalChain {
  eventId: string
  chainLength: number
  chain: AgentEvent[]
  chainComplete?: boolean
  orphan?: boolean
  depthTruncated?: boolean
  scopedAgentLimited?: boolean
  print(): void
}

export interface ImpactNode extends AgentEvent {
  depth: number
}

export interface ImpactTree {
  eventId: string
  nodeCount: number
  truncated: boolean
  depthTruncated: boolean
  nodes: ImpactNode[]
  print(): void
}

export interface AgentState {
  agent: string
  at: Date
  eventCount: number
  state: Record<string, unknown>
}

export interface AgentInfo {
  agent: string
  firstSeen: Date
  lastSeen: Date
  eventCount: number
}

export class ZizkaDBError extends Error {
  constructor(
    message: string,
    public statusCode?: number,
  ) {
    super(message)
    this.name = 'ZizkaDBError'
  }
}

export class AuthError extends ZizkaDBError {
  constructor(message: string) {
    super(message, 401)
    this.name = 'AuthError'
  }
}

export class NotFoundError extends ZizkaDBError {
  constructor(message: string) {
    super(message, 404)
    this.name = 'NotFoundError'
  }
}

export class AgentScopeError extends ZizkaDBError {
  constructor(message: string) {
    super(message, 403)
    this.name = 'AgentScopeError'
  }
}

/** The agent is suspended: thrown by `guard()` so the agent stops acting. */
export class AgentSuspendedError extends ZizkaDBError {
  constructor(message: string, public status: Record<string, unknown> = {}) {
    super(message)
    this.name = 'AgentSuspendedError'
  }
}

export class RateLimitError extends ZizkaDBError {
  constructor(message: string) {
    super(message, 429)
    this.name = 'RateLimitError'
  }
}

export interface BatchEvent extends LogOptions {
  /** Position of an earlier event in the same batch to use as parent. */
  parentIndex?: number
}

export interface BatchResultItem {
  index: number
  ok: boolean
  eventId?: string
  sequenceNo?: number
  duplicate?: boolean
  status?: number
  error?: unknown
}

export interface BatchResult {
  written: number
  failed: number
  results: BatchResultItem[]
}

export interface LogForkOptions {
  agent: string
  /** Each branch to log in order. All share the same fork parent. */
  events: {
    event: string
    data: Record<string, unknown>
    metadata?: Record<string, unknown>
    importance?: number
  }[]
  /** Session ID to use for all events (defaults to the lineage context's session). */
  sessionId?: string
}

export type ReviewDecision = 'approved' | 'overridden' | 'rejected'

export interface LogReviewOptions {
  agent: string
  /** event_id of the decision that was reviewed. */
  decisionId: string
  decision: ReviewDecision
  /** The person who reviewed, as your own system names them. */
  reviewer: string
  reason?: string
  sessionId?: string
  metadata?: Record<string, unknown>
}

export interface LogChangeOptions {
  agent: string
  version: string
  summary: string
  model?: string
  /** The prompt text: only its SHA-256 is sent. */
  prompt?: string
  promptSha256?: string
  tools?: string[]
  config?: Record<string, unknown>
  tested?: string
  approvedBy?: string
}

export interface SetThresholdOptions {
  agent: string
  check: string
  /** Minimum pass rate, 0 to 100. */
  minPassPct: number
  /** Results needed before the threshold is judged. Default 30. */
  minSamples?: number
  note?: string
}
