// Acceptance tests for the Factory view's pure logic (src/lib/factory.ts).
// Node's built-in runner with its built-in type stripping (Node 22.18+), no dependencies:
//   node --test src/lib/factory.test.ts
// tsconfig excludes *.test.ts, so tsc and vite never see this file.
// Requirement numbers (R16..R21) refer to the change's requirements.md.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import {
  LEDGER_STALE_MS,
  dailyByRole,
  dash,
  fmtHours,
  fmtPct,
  fmtUsd,
  included,
  ledgerState,
  monthLabel,
  monthOf,
  monthTotals,
  monthlySeries,
  requestRows,
  safeLink,
} from './factory.ts'

const sample = JSON.parse(fs.readFileSync(new URL('../../data/factory.json', import.meta.url), 'utf8'))

const H = 3600_000
const KPI_KEYS = ['merged', 'hours', 'apiUsd', 'usdPerHour', 'reworkShare', 'firstPassRate', 'medianLead', 'ownerTouches']
const near = (a: unknown, b: number, msg?: string) => {
  assert.equal(typeof a, 'number', msg)
  assert.ok(Math.abs((a as number) - b) < 1e-9, `${msg ?? ''} ${a} ≈ ${b}`)
}

// --- fixtures ------------------------------------------------------------------------------------

const spend = (api: number, runs = 1, t = [10, 20, 30, 40]) => ({
  runs, errors: 0, tokens: { input: t[0], output: t[1], cache_write: t[2], cache_read: t[3] }, api_usd: api, model_minutes: 1,
})
const month = (m: string, o: Record<string, unknown> = {}) => ({
  month: m, merged: 0, delivered_hours: 0, spend: spend(0), rework_api_usd: 0, rework_share: 0,
  api_usd_per_delivered_hour: null, first_pass_rate: null, median_lead_hours: null, owner_touches: null, ...o,
})
const req = (issue: number, o: Record<string, unknown> = {}) => ({
  issue_repo: 'example-org/app', issue, app: 'web', kind: 'feature', status: 'merged',
  created_at: '2026-12-01T00:00:00Z', approved_at: null, first_pr_at: null, merged_at: null,
  estimate_hours_upfront: null, estimate_hours_final: null, delivered_hours: 0, estimate_source: null,
  spend: spend(1), by_phase: {}, by_role: {}, fix_rounds: 0, revisions: 0, first_pass: false, owner_touches: null,
  retries: 0, lead_hours: null, approval_wait_hours: null, review_wait_hours: null, ...o,
})
const suite = (name: string, o: Record<string, unknown> = {}) => ({
  suite: name, status: 'ok', titles: false, error: null, generated_at: '2026-12-15T00:00:00Z', engine: 'e',
  months: [], days: [], requests: [], ...o,
})

// Two ok suites with a December row each, plus requests merged in December (and one in November).
const A = suite('alpha', {
  titles: true,
  months: [
    month('2026-11', { merged: 1, delivered_hours: 2, spend: spend(4) }),
    month('2026-12', {
      merged: 2, delivered_hours: 10, spend: spend(30), rework_api_usd: 3, rework_share: 0.1,
      api_usd_per_delivered_hour: 3, first_pass_rate: 0.5, median_lead_hours: 15, owner_touches: 2,
    }),
  ],
  requests: [
    req(1, { created_at: '2026-12-02T00:00:00Z', merged_at: '2026-12-03T00:00:00Z', first_pass: true, lead_hours: 10,
      title: 'Alpha one', url: 'https://example.com/a/1' }),
    req(2, { created_at: '2026-12-05T00:00:00Z', merged_at: '2026-12-06T00:00:00Z', first_pass: false, lead_hours: 20,
      title: 'Alpha two', url: 'http://example.com/a/2' }),
    req(3, { created_at: '2026-11-20T00:00:00Z', merged_at: '2026-11-21T00:00:00Z', first_pass: true, lead_hours: 99 }),
  ],
})
const B = suite('beta', {
  months: [
    month('2026-12', {
      merged: 1, delivered_hours: 5, spend: spend(15), rework_api_usd: 6, rework_share: 0.4,
      api_usd_per_delivered_hour: 3, first_pass_rate: 1, median_lead_hours: 30, owner_touches: null,
    }),
    month('2027-01', { merged: 1, delivered_hours: 1, spend: spend(2) }),
  ],
  requests: [
    req(7, { created_at: '2026-12-08T00:00:00Z', merged_at: '2026-12-09T00:00:00Z', first_pass: true, lead_hours: 30 }),
    req(8, { created_at: null, status: 'open' }),
    req(9, { created_at: '2026-12-10T00:00:00Z', status: 'open', lead_hours: null }),
  ],
})
const GONE = suite('gone', {
  status: 'missing', error: 'fetch timed out', generated_at: null, engine: null,
  // A missing suite is published with empty arrays; give it data anyway to prove it is ignored.
  months: [month('2026-12', { merged: 100, delivered_hours: 100, spend: spend(1000), rework_api_usd: 500 })],
  requests: [req(50, { merged_at: '2026-12-04T00:00:00Z', first_pass: true, lead_hours: 1 })],
})

// --- R17: month helpers --------------------------------------------------------------------------

test('R17: monthOf is the UTC month and monthLabel reads like "Dec 2026"', () => {
  assert.equal(monthOf(Date.parse('2026-12-31T23:30:00Z')), '2026-12')
  assert.equal(monthOf(Date.parse('2027-01-01T00:10:00Z')), '2027-01')
  assert.equal(monthLabel('2026-12'), 'Dec 2026')
  assert.equal(monthLabel('2027-01'), 'Jan 2027')
})

// --- R16 / R17: KPI tiles ------------------------------------------------------------------------

test('R16/R17: one suite selected equals its month row exactly', () => {
  const k = monthTotals([A, B], 'alpha', '2026-12')
  const pick = (o: Record<string, unknown>) => Object.fromEntries(KPI_KEYS.map((f) => [f, o[f]]))
  assert.deepEqual(
    pick(k),
    { merged: 2, hours: 10, apiUsd: 30, usdPerHour: 3, reworkShare: 0.1, firstPassRate: 0.5, medianLead: 15, ownerTouches: 2 },
  )
  const kb = monthTotals([A, B], 'beta', '2026-12')
  assert.equal(kb.ownerTouches, null)
  assert.equal(kb.firstPassRate, 1)
})

test('R16/R17: "all" sums counts and recomputes ratios across suites', () => {
  const k = monthTotals([A, B], 'all', '2026-12')
  assert.equal(k.merged, 3)
  near(k.hours, 15)
  near(k.apiUsd, 45)
  near(k.usdPerHour, 45 / 15, 'Σ$ ÷ Σh')
  near(k.reworkShare, (3 + 6) / 45, 'Σrework ÷ Σ$')
  // From requests merged in December: alpha#1 (fp, 10h), alpha#2 (not fp, 20h), beta#7 (fp, 30h).
  near(k.firstPassRate, 2 / 3, 'first-pass merged ÷ merged that month')
  near(k.medianLead, 20, 'median lead of requests merged that month')
  assert.equal(k.ownerTouches, 2, 'sum of non-null month values')
})

test('R17: ownerTouches under "all" is null when every suite has null', () => {
  const k = monthTotals([B, suite('c', { months: [month('2026-12')] })], 'all', '2026-12')
  assert.equal(k.ownerTouches, null)
})

test('R17: a suite with no row for the month gives zeros and null ratios', () => {
  const k = monthTotals([A, B], 'alpha', '2027-01')
  assert.equal(k.merged, 0)
  assert.equal(k.hours, 0)
  assert.equal(k.apiUsd, 0)
  for (const f of ['usdPerHour', 'reworkShare', 'firstPassRate', 'medianLead'] as const) assert.equal(k[f], null, f)
  assert.ok(k.ownerTouches === null || k.ownerTouches === 0)
})

test('R17: no denominator gives null under "all"', () => {
  const k = monthTotals([A, B], 'all', '2030-01')
  assert.equal(k.merged, 0)
  for (const f of ['usdPerHour', 'reworkShare', 'firstPassRate', 'medianLead'] as const) assert.equal(k[f], null, f)
})

test('R17: a single suite with zero API $ has null rework share', () => {
  const s = suite('z', { months: [month('2026-12', { merged: 1, delivered_hours: 2, spend: spend(0), rework_share: 0 })] })
  assert.equal(monthTotals([s], 'z', '2026-12').reworkShare, null)
})

test('R17: null and non-finite values render as "—"', () => {
  assert.equal(dash(null), '—')
  assert.equal(dash(undefined), '—')
  for (const f of [fmtUsd, fmtHours, fmtPct]) {
    assert.equal(f(null), '—')
    assert.equal(f(Number.NaN), '—')
    assert.equal(f(Number.POSITIVE_INFINITY), '—')
    assert.notEqual(f(1.5), '—')
  }
  assert.match(fmtPct(0.25), /25/)
})

// --- R21: ledger age, STALE, MISSING -------------------------------------------------------------

test('R21: ledger older than 48 h is stale, 47 h is not, missing is missing', () => {
  assert.equal(LEDGER_STALE_MS, 48 * H)
  const now = Date.parse('2026-12-17T12:00:00Z')
  const at = (h: number) => suite('s', { generated_at: new Date(now - h * H).toISOString() })
  assert.equal(ledgerState(at(49), now), 'stale')
  assert.equal(ledgerState(at(47), now), 'ok')
  assert.equal(ledgerState(GONE, now), 'missing')
})

test('R21: missing suites are excluded from "all" and its totals', () => {
  assert.deepEqual(included([A, GONE, B], 'all').map((s) => s.suite), ['alpha', 'beta'])
  assert.deepEqual(monthTotals([A, GONE, B], 'all', '2026-12'), monthTotals([A, B], 'all', '2026-12'))
  assert.deepEqual(monthlySeries([A, GONE, B], 'all'), monthlySeries([A, B], 'all'))
  assert.deepEqual(requestRows([A, GONE, B], 'all').map((r) => `${r.suite}#${r.issue}`),
    requestRows([A, B], 'all').map((r) => `${r.suite}#${r.issue}`))
})

test('R16: selecting one suite includes only that suite', () => {
  assert.deepEqual(included([A, B], 'beta').map((s) => s.suite), ['beta'])
  assert.ok(requestRows([A, B], 'beta').every((r) => r.suite === 'beta'))
})

// --- R18: monthly series -------------------------------------------------------------------------

test('R18: monthly series covers the union of months, sorted, recomputed like the tiles', () => {
  const all = monthlySeries([A, B], 'all')
  assert.deepEqual(all.map((r) => r.month), ['2026-11', '2026-12', '2027-01'])
  for (const r of all) {
    const k = monthTotals([A, B], 'all', r.month)
    near(r.hours, k.hours, r.month)
    near(r.apiUsd, k.apiUsd, r.month)
    assert.equal(r.reworkShare, k.reworkShare)
  }
  const one = monthlySeries([A, B], 'alpha')
  assert.ok(one.every((r) => r.month === '2026-11' || r.month === '2026-12'))
  assert.equal(one.find((r) => r.month === '2026-12')?.reworkShare, 0.1)
})

// --- R19: daily usage by role --------------------------------------------------------------------

test('R19: daily by role covers the last 30 dates with data, summed across apps and suites', () => {
  const days: Record<string, unknown>[] = []
  const base = Date.parse('2026-10-01T00:00:00Z')
  const dates: string[] = []
  for (let i = 0; i < 40; i++) {
    const date = new Date(base + i * 2 * 24 * H).toISOString().slice(0, 10) // gaps between dates
    dates.push(date)
    days.push({ date, app: 'web', role: 'engineer', ...spend(2, 1, [1, 2, 3, 4]) })
    days.push({ date, app: 'api', role: 'engineer', ...spend(1, 2, [1, 1, 1, 1]) })
    days.push({ date, app: 'web', role: 'tester', ...spend(0.5, 1) })
  }
  const s1 = suite('s1', { days })
  const s2 = suite('s2', { days: [{ date: dates[39], app: 'x', role: 'engineer', ...spend(10, 4, [0, 0, 0, 100]) }] })
  const { roles, rows } = dailyByRole([s1, s2], 'all')
  assert.equal(rows.length, 30)
  assert.deepEqual(new Set(rows.map((r) => r.date)), new Set(dates.slice(10)))
  assert.deepEqual(roles, ['engineer', 'tester'], 'ordered by total $')
  const last = rows.find((r) => r.date === dates[39])!
  near(last.engineer, 2 + 1 + 10)
  assert.equal(last['engineer|runs'], 1 + 2 + 4)
  assert.equal(last['engineer|fresh'], (1 + 2 + 3) + (1 + 1 + 1) + 0, 'fresh = input + output + cache writes')
  assert.equal(last['engineer|cache'], 4 + 1 + 100)
  assert.ok(dailyByRole([s1], 'all', 7).rows.length === 7)
  assert.ok(dailyByRole([s1, s2], 's2').rows.length === 1)
})

// --- R20: requests table -------------------------------------------------------------------------

test('R20: request rows are newest first with nulls last, tagged with suite and titles', () => {
  const rows = requestRows([A, B], 'all')
  assert.deepEqual(rows.map((r) => `${r.suite}#${r.issue}`), ['beta#9', 'beta#7', 'alpha#2', 'alpha#1', 'alpha#3', 'beta#8'])
  assert.equal(rows[0].titles, false)
  assert.equal(rows.find((r) => r.suite === 'alpha')!.titles, true)
})

test('R20: safeLink only links https URLs of suites with titles on', () => {
  assert.equal(safeLink(A, 'https://example.com/a/1'), 'https://example.com/a/1')
  assert.equal(safeLink(A, 'http://example.com/a/2'), undefined)
  assert.equal(safeLink(A, 'javascript:alert(1)'), undefined)
  assert.equal(safeLink(A, undefined), undefined)
  assert.equal(safeLink(B, 'https://github.com/example-org/app/issues/7'), undefined)
})

// --- Against the shipped sample (acceptance criteria wording) -------------------------------------

test('R16/R17 (sample): "all" Merged and $/h for a sample month; one suite equals its row', () => {
  const ok = sample.suites.filter((s: { status: string }) => s.status === 'ok')
  const m = '2026-12'
  const rows = ok.map((s: { months: { month: string }[] }) => s.months.find((x) => x.month === m))
  assert.ok(rows.every(Boolean), 'both sample suites have a 2026-12 row')
  const k = monthTotals(sample.suites, 'all', m)
  assert.equal(k.merged, rows.reduce((a: number, r: { merged: number }) => a + r.merged, 0))
  const usd = rows.reduce((a: number, r: { spend: { api_usd: number } }) => a + r.spend.api_usd, 0)
  const hrs = rows.reduce((a: number, r: { delivered_hours: number }) => a + r.delivered_hours, 0)
  near(k.usdPerHour, usd / hrs)
  for (const s of ok) {
    const r = s.months.find((x: { month: string }) => x.month === m)
    const one = monthTotals(sample.suites, s.suite, m)
    assert.equal(one.merged, r.merged)
    assert.equal(one.hours, r.delivered_hours)
    assert.equal(one.apiUsd, r.spend.api_usd)
    assert.equal(one.usdPerHour, r.api_usd_per_delivered_hour)
    assert.equal(one.reworkShare, r.spend.api_usd ? r.rework_share : null)
    assert.equal(one.firstPassRate, r.first_pass_rate)
    assert.equal(one.medianLead, r.median_lead_hours)
    assert.equal(one.ownerTouches, r.owner_touches)
  }
})

test('R17 (sample): a month with first_pass_rate null shows "—"', () => {
  let found = false
  for (const s of sample.suites) {
    for (const r of s.months) {
      if (r.first_pass_rate !== null) continue
      found = true
      const k = monthTotals(sample.suites, s.suite, r.month)
      assert.equal(k.firstPassRate, null)
      assert.equal(fmtPct(k.firstPassRate), '—')
    }
  }
  assert.ok(found)
})

test('R20 (sample): the titles:false suite never yields a title or a link', () => {
  const priv = sample.suites.find((s: { titles: boolean }) => s.titles === false)
  const rows = requestRows(sample.suites, priv.suite)
  assert.ok(rows.length >= 10)
  for (const r of rows) {
    assert.equal(r.title, undefined)
    assert.equal(safeLink(priv, r.url), undefined)
    for (const p of r.prs ?? []) assert.equal(safeLink(priv, p), undefined)
  }
})

test('R19 (sample): daily by role shows at most 30 dates and 4+ roles', () => {
  const { roles, rows } = dailyByRole(sample.suites, 'all')
  assert.ok(rows.length > 0 && rows.length <= 30)
  assert.ok(roles.length >= 4)
})

test('R21 (sample): the sample ledgers are STALE today', () => {
  for (const s of sample.suites) assert.equal(ledgerState(s, Date.parse('2026-12-17T00:00:00Z')), 'stale')
})
