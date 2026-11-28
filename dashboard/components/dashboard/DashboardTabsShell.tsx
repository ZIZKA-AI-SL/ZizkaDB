'use client'

import { Suspense, type ReactNode } from 'react'
import { usePathname } from 'next/navigation'
import { BrandLogo } from '@/components/BrandLogo'
import { Tabs, type TabItem } from '@/components/ui/Tabs'
import { AgentSelector } from '@/components/dashboard/AgentSelector'
import { AccountMenu } from '@/components/dashboard/AccountMenu'
import { useAgents } from '@/hooks/useAgents'
import { useSelectedAgent } from '@/hooks/useSelectedAgent'
import { colors } from '@/lib/design-tokens'
import { TelemetryUpdatesPrompt } from '@/components/dashboard/TelemetryUpdatesPrompt'

/** Dashboard tabs, in display order. */
const BASE_TABS = [
  { href: '/dashboard/activity', label: 'Activity' },
  { href: '/dashboard/behavior', label: 'Agent Behavior' },
  { href: '/dashboard/reports', label: 'Reports' },
  { href: '/dashboard/suggestions', label: 'Suggestions' },
]

export function DashboardTabsShell({ children }: { children: ReactNode }) {
  return (
    // useSearchParams (via useSelectedAgent) requires a Suspense boundary,
    // otherwise Next bails out of static rendering at build time.
    <Suspense fallback={<ShellFallback>{children}</ShellFallback>}>
      <ShellInner>{children}</ShellInner>
    </Suspense>
  )
}

function ShellFallback({ children }: { children: ReactNode }) {
  return (
    <div className="min-h-screen" style={{ background: colors.bg }}>
      <main className="max-w-7xl mx-auto px-4 sm:px-6 py-6">{children}</main>
    </div>
  )
}

function ShellInner({ children }: { children: ReactNode }) {
  const pathname = usePathname()

  const { agents } = useAgents()
  const { agentId, selectAgent } = useSelectedAgent(agents)

  // Carry the selected agent across tab navigation so context isn't lost.
  const agentQuery = agentId ? `?agent=${encodeURIComponent(agentId)}` : ''
  const items: TabItem[] = BASE_TABS.map((t) => ({
    label: t.label,
    href: `${t.href}${agentQuery}`,
    active: pathname === t.href || pathname.startsWith(`${t.href}/`),
  }))

  return (
    <div className="min-h-screen flex flex-col" style={{ background: colors.bg }}>
      <header
        className="sticky top-0 z-40"
        style={{ background: colors.surfaceAlt, borderBottom: `1px solid ${colors.border}` }}
      >
        <div className="max-w-7xl mx-auto px-4 sm:px-6">
          {/* Brand + agent context + account */}
          <div className="flex items-center justify-between gap-3 h-14">
            <div className="flex items-center gap-2 min-w-0">
              <BrandLogo variant="mark" showWordmark={false} href="/dashboard" />
              <span className="font-semibold text-sm" style={{ color: colors.textStrong }}>
                ZizkaDB
              </span>
            </div>

            <div className="flex items-center gap-2 shrink-0">
              <AgentSelector agents={agents} selected={agentId} onSelect={selectAgent} />
              <AccountMenu />
            </div>
          </div>

          <Tabs items={items} />
        </div>
      </header>

      <main className="flex-1 max-w-7xl mx-auto w-full px-4 sm:px-6 py-6">{children}</main>
      <TelemetryUpdatesPrompt />
    </div>
  )
}
