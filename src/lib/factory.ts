// Pure logic behind the Factory view (#/factory): month totals, the "All suites" recomputation,
// series for the charts, request rows and ledger staleness. Type imports only, so `node --test`
// can load this file directly (src/lib/factory.test.ts).
import type { FactoryDay, FactoryRequest, FactorySuite } from '../types'

/** The ledger publishes nightly: one missed night is tolerated before a suite shows STALE. */
export const LEDGER_STALE_MS = 48 * 3600_000

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** The UTC month of a wall-clock time, as YYYY-MM. */
export function monthOf(now: number): string {
  return new Date(now).toISOString().slice(0, 7)
}

/** "2026-12" → "Dec 2026" */
export function monthLabel(month: string): string {
  const [y, m] = month.split('-')
  return `${MONTHS[Number(m) - 1] ?? m} ${y}`
}

export type LedgerState = 'ok' | 'stale' | 'missing'

export function ledgerState(s: FactorySuite, now: number): LedgerState {
  if (s.status !== 'ok' || !s.generated_at) return 'missing'
  return now - Date.parse(s.generated_at) > LEDGER_STALE_MS ? 'stale' : 'ok'
}

/** 'all' = every suite that was read this run (missing suites stay out of the totals); otherwise that one suite. */
export function included(suites: FactorySuite[], sel: string): FactorySuite[] {
  return sel === 'all' ? suites.filter((s) => s.status === 'ok') : suites.filter((s) => s.suite === sel)
}

export interface Kpis {
  merged: number
  hours: number
  apiUsd: number
  usdPerHour: number | null
  reworkShare: number | null
  firstPassRate: number | null
  medianLead: number | null
  ownerTouches: number | null
}

const div = (a: number, b: number) => (b ? a / b : null)
const isoMonth = (iso: string | null) => {
  if (!iso) return null
  const t = Date.parse(iso)
  return Number.isNaN(t) ? null : new Date(t).toISOString().slice(0, 7)
}

export function median(xs: number[]): number | null {
  if (!xs.length) return null
  const s = [...xs].sort((a, b) => a - b)
  const mid = s.length >> 1
  return s.length % 2 ? s[mid] : (s[mid - 1] + s[mid]) / 2
}

/** The KPI tiles for one month. One suite: its month row as published. All: summed, ratios recomputed. */
export function monthTotals(suites: FactorySuite[], sel: string, month: string): Kpis {
  const inc = included(suites, sel)
  if (sel !== 'all') {
    const row = inc[0]?.months.find((m) => m.month === month)
    if (!row) {
      return { merged: 0, hours: 0, apiUsd: 0, usdPerHour: null, reworkShare: null, firstPassRate: null, medianLead: null, ownerTouches: null }
    }
    return {
      merged: row.merged,
      hours: row.delivered_hours,
      apiUsd: row.spend.api_usd,
      usdPerHour: row.api_usd_per_delivered_hour,
      reworkShare: row.spend.api_usd ? row.rework_share : null,
      firstPassRate: row.first_pass_rate,
      medianLead: row.median_lead_hours,
      ownerTouches: row.owner_touches,
    }
  }
  let merged = 0
  let hours = 0
  let apiUsd = 0
  let rework = 0
  let touches: number | null = null
  for (const s of inc) {
    const row = s.months.find((m) => m.month === month)
    if (!row) continue
    merged += row.merged
    hours += row.delivered_hours
    apiUsd += row.spend.api_usd
    rework += row.rework_api_usd
    if (row.owner_touches != null) touches = (touches ?? 0) + row.owner_touches
  }
  const mergedReqs = inc.flatMap((s) => s.requests).filter((r) => isoMonth(r.merged_at) === month)
  return {
    merged,
    hours,
    apiUsd,
    usdPerHour: div(apiUsd, hours),
    reworkShare: div(rework, apiUsd),
    firstPassRate: div(mergedReqs.filter((r) => r.first_pass).length, mergedReqs.length),
    medianLead: median(mergedReqs.map((r) => r.lead_hours).filter((h): h is number => h != null)),
    ownerTouches: touches,
  }
}

export interface MonthPoint {
  month: string
  hours: number
  apiUsd: number
  reworkShare: number | null
}

/** One point per month any selected suite has, oldest first, computed exactly like the tiles. */
export function monthlySeries(suites: FactorySuite[], sel: string): MonthPoint[] {
  const months = [...new Set(included(suites, sel).flatMap((s) => s.months.map((m) => m.month)))].sort()
  return months.map((month) => {
    const k = monthTotals(suites, sel, month)
    return { month, hours: k.hours, apiUsd: k.apiUsd, reworkShare: k.reworkShare }
  })
}

export type DailyRow = { date: string } & Record<string, number | string>

/**
 * API $ per day by role over the last `n` dates that have data, summed across apps and suites.
 * Each row also carries `<role>|runs`, `<role>|fresh` (input + output + cache writes) and `<role>|cache` for the tooltip.
 */
export function dailyByRole(suites: FactorySuite[], sel: string, n = 30): { roles: string[]; rows: DailyRow[] } {
  const all: FactoryDay[] = included(suites, sel).flatMap((s) => s.days)
  const dates = [...new Set(all.map((d) => d.date))].sort().slice(-n)
  const keep = new Set(dates)
  const days = all.filter((d) => keep.has(d.date))
  const total = new Map<string, number>()
  for (const d of days) total.set(d.role, (total.get(d.role) ?? 0) + d.api_usd)
  const roles = [...total.keys()].sort((a, b) => total.get(b)! - total.get(a)! || a.localeCompare(b))
  const byDate = new Map<string, DailyRow>()
  for (const date of dates) {
    const row: DailyRow = { date }
    for (const r of roles) {
      row[r] = 0
      row[`${r}|runs`] = 0
      row[`${r}|fresh`] = 0
      row[`${r}|cache`] = 0
    }
    byDate.set(date, row)
  }
  for (const d of days) {
    const row = byDate.get(d.date)!
    const t = d.tokens
    row[d.role] = (row[d.role] as number) + d.api_usd
    row[`${d.role}|runs`] = (row[`${d.role}|runs`] as number) + d.runs
    row[`${d.role}|fresh`] = (row[`${d.role}|fresh`] as number) + t.input + t.output + t.cache_write
    row[`${d.role}|cache`] = (row[`${d.role}|cache`] as number) + t.cache_read
  }
  return { roles, rows: dates.map((d) => byDate.get(d)!) }
}

export type RequestRow = FactoryRequest & { suite: string; titles: boolean }

/** Requests of the selected suites, newest first; requests with no created time go last. */
export function requestRows(suites: FactorySuite[], sel: string): RequestRow[] {
  const rows = included(suites, sel).flatMap((s) => s.requests.map((r) => ({ ...r, suite: s.suite, titles: s.titles === true })))
  const t = (r: RequestRow) => (r.created_at ? Date.parse(r.created_at) : Number.NEGATIVE_INFINITY)
  return rows.sort((a, b) => t(b) - t(a))
}

/** A link only for suites whose titles may be public, and only to https URLs. */
export function safeLink(s: Pick<FactorySuite, 'titles'>, url?: string | null): string | undefined {
  return s.titles === true && typeof url === 'string' && url.startsWith('https://') ? url : undefined
}

const ok = (v: number | null | undefined): v is number => typeof v === 'number' && Number.isFinite(v)
export const dash = (v: number | string | null | undefined): string => (v == null || (typeof v === 'number' && !Number.isFinite(v)) ? '—' : String(v))
export const fmtUsd = (v: number | null | undefined) => (ok(v) ? `$${v.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : '—')
export const fmtHours = (v: number | null | undefined) => (ok(v) ? `${Math.round(v * 10) / 10}` : '—')
export const fmtPct = (v: number | null | undefined) => (ok(v) ? `${Math.round(v * 100)}%` : '—')
