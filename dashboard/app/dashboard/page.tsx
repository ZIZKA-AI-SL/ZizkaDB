import { redirect } from 'next/navigation'

/**
 * Dashboard entry point.
 *
 * The agent lives in Activity, so `/dashboard` forwards to the default tab.
 */
export default function DashboardIndexPage() {
  redirect('/dashboard/activity')
}
