'use client'

import type { ApiKeyQuota } from '@/hooks/useApiKeyQuota'
import { IS_SELF_HOSTED } from '@/lib/constants'

/**
 * Account-wide API key usage indicator. Renders nothing when the plan is
 * unlimited (self-host, enforcement off, or an uncapped plan) so it adds zero
 * friction for those users. The label is explicitly account-wide because the
 * count is tenant-total even on a single agent's page.
 */
export function ApiKeyUsage({
  quota,
  className,
}: {
  quota: ApiKeyQuota
  className?: string
}) {
  if (quota.loading || quota.unlimited || quota.limit === null) return null

  const { used, limit, at_limit } = quota
  const pct = Math.min(100, Math.round((used / limit) * 100))
  const accent = at_limit ? '#c62828' : '#15803d'

  return (
    <div className={className} aria-live="polite">
      <div className="flex items-center justify-between text-xs mb-1">
        <span style={{ color: '#2a2d45' }}>Account API keys</span>
        <span style={{ color: at_limit ? '#c62828' : '#2a2d45' }}>
          {used} / {limit} used
        </span>
      </div>
      <div
        className="h-1.5 rounded-full overflow-hidden"
        style={{ background: '#eef0f8' }}
        role="progressbar"
        aria-valuenow={used}
        aria-valuemin={0}
        aria-valuemax={limit}
      >
        <div className="h-full rounded-full" style={{ width: `${pct}%`, background: accent }} />
      </div>
      {at_limit && (
        <p className="text-xs mt-1.5" style={{ color: '#c62828' }}>
          {IS_SELF_HOSTED
            ? 'You\'ve reached the API key limit for this server. Raise API_KEY_LIMIT_<plan> in your server env to create more.'
            : 'You\'ve reached the maximum number of API keys allowed for your current plan. Please upgrade your subscription to create additional API keys.'}
        </p>
      )}
    </div>
  )
}
