/**
 * Redact personal data and secrets in the SDK, before an event leaves your app.
 *
 * `new ZizkaDB({ redact: ['email', 'iban'], redactKeys: ['customer_name'] })`:
 * - `redact`: patterns replaced inside any string of `data` and `metadata` with
 *   `[REDACTED:<kind>]`: email, phone, card (Luhn-checked), iban, ipv4.
 * - `redactKeys`: field names whose values become `[REDACTED]` at any depth
 *   (case-insensitive). Common secret names are always included once
 *   redaction is on.
 *
 * Same rules as the server's REDACT_PATTERNS / REDACT_KEYS and the Python SDK.
 * The number of values redacted is recorded as `metadata.sdk_redacted`.
 */

export type RedactPattern = 'email' | 'phone' | 'card' | 'iban' | 'ipv4'

const PATTERNS: Record<RedactPattern, RegExp> = {
  // The "@" part is optional so each run of address characters is read once.
  // Requiring it made long text without "@" take quadratic time; a match
  // without it is left alone (see redactString).
  email: /[A-Za-z0-9._%+-]+(@[A-Za-z0-9.-]+\.[A-Za-z]{2,})?/g,
  // Ids often contain long digit groups. Phone and card match a whole UUID first
  // (group 1), which is then left alone.
  phone: /(\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b)|(?<![\w+])\+?\d[\d\s().-]{7,}\d(?!\w)/g,
  card: /(\b[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}\b)|(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)/g,
  iban: /\b[A-Z]{2}\d{2}(?:[ ]?[A-Z0-9]){11,30}\b/g,
  ipv4: /\b(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)\b/g,
}

const SECRET_KEYS = [
  'password', 'passwd', 'pwd', 'secret', 'client_secret', 'api_key', 'apikey',
  'access_token', 'refresh_token', 'id_token', 'auth_token', 'authorization',
  'private_key', 'secret_key', 'session_token', 'cookie', 'set-cookie',
]

// Metadata the SDK and server rely on; never rewritten.
const KEEP_METADATA = ['agent_version', 'subject_id', 'sdk_redacted']

function luhnOk(digits: string): boolean {
  let total = 0
  const parity = digits.length % 2
  for (let i = 0; i < digits.length; i++) {
    let d = Number(digits[i])
    if (i % 2 === parity) {
      d *= 2
      if (d > 9) d -= 9
    }
    total += d
  }
  return total % 10 === 0
}

/** A card number also looks like a phone number, so check for cards first. */
function cardBeforePhone(patterns: RedactPattern[]): RedactPattern[] {
  if (!patterns.includes('card') || !patterns.includes('phone')) return patterns
  const rest = patterns.filter((p) => p !== 'card')
  const at = rest.indexOf('phone')
  return [...rest.slice(0, at), 'card', ...rest.slice(at)]
}

export class Redactor {
  readonly enabled: boolean
  private readonly patterns: RedactPattern[]
  private readonly keys: Set<string>

  constructor(patterns: string[] = [], keys: string[] = []) {
    const unknown = patterns.filter((p) => !(p.toLowerCase() in PATTERNS))
    if (unknown.length) {
      throw new Error(`Unknown redact pattern(s): ${unknown.join(', ')}. Use: ${Object.keys(PATTERNS).join(', ')}`)
    }
    this.patterns = cardBeforePhone(patterns.map((p) => p.toLowerCase() as RedactPattern))
    const extra = keys.map((k) => k.trim().toLowerCase()).filter(Boolean)
    this.enabled = this.patterns.length > 0 || extra.length > 0
    this.keys = new Set(this.enabled ? [...SECRET_KEYS, ...extra] : [])
  }

  private redactString(value: string, counter: { n: number }): string {
    let out = value
    for (const kind of this.patterns) {
      out = out.replace(PATTERNS[kind], (match, group) => {
        if (kind === 'email' && !group) return match
        if ((kind === 'phone' || kind === 'card') && group) return match
        if (kind === 'card' && !luhnOk(match.replace(/\D/g, ''))) return match
        counter.n += 1
        return `[REDACTED:${kind}]`
      })
    }
    return out
  }

  private walk(value: unknown, counter: { n: number }): unknown {
    if (Array.isArray(value)) return value.map((v) => this.walk(v, counter))
    if (value && typeof value === 'object' && !(value instanceof Date)) {
      const out: Record<string, unknown> = {}
      for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
        if (this.keys.has(k.toLowerCase()) && v !== null && v !== undefined && v !== '') {
          counter.n += 1
          out[k] = '[REDACTED]'
        } else {
          out[k] = this.walk(v, counter)
        }
      }
      return out
    }
    if (typeof value === 'string' && this.patterns.length) return this.redactString(value, counter)
    return value
  }

  /** Redacted copies of data and metadata (inputs are not modified). */
  apply(
    data: Record<string, unknown>,
    metadata: Record<string, unknown> | null,
  ): { data: Record<string, unknown>; metadata: Record<string, unknown> | null } {
    if (!this.enabled) return { data, metadata }
    const counter = { n: 0 }
    const outData = this.walk(data, counter) as Record<string, unknown>
    let outMeta = metadata
    if (metadata) {
      const kept: Record<string, unknown> = {}
      const rest: Record<string, unknown> = {}
      for (const [k, v] of Object.entries(metadata)) (KEEP_METADATA.includes(k) ? kept : rest)[k] = v
      outMeta = { ...(this.walk(rest, counter) as Record<string, unknown>), ...kept }
    }
    if (counter.n) outMeta = { ...(outMeta ?? {}), sdk_redacted: counter.n }
    return { data: outData, metadata: outMeta }
  }
}
