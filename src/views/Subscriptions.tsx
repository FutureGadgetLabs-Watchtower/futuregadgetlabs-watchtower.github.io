import { useMemo, useState } from 'react'
import { Bar as RBar, BarChart, CartesianGrid, Line, LineChart, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { subscriptions, velocity } from '../data'
import { compact, num, shortDate } from '../lib/format'
import type { SubscriptionRow } from '../types'
import { axisProps, ChartTooltip, gridProps, Legend, SERIES } from '../components/charts'
import { Panel, Segmented, Select, Stat } from '../components/ui'

type Group = 'category' | 'center' | 'project' | 'account'
type Measure = 'fresh' | 'all'
type Range = '28' | '84' | 'all'

const CAT = [
  { key: 'development', label: 'Building (development)', color: 'var(--color-scan)' },
  { key: 'workflow', label: 'Running (app workflows)', color: 'var(--color-nixie)' },
  { key: 'maintenance', label: 'Maintaining (devops)', color: '#9887ef' },
]
const ACCT: Record<string, string> = { A: '#338ced', B: '#e76624', C: '#00a888', '?': '#6b7a90' }
const CENTER = [
  { key: 'rnd', label: 'R&D (build + maintain)', color: 'var(--color-scan)' },
  { key: 'runtime', label: 'Runtime (apps running)', color: 'var(--color-nixie)' },
]
const centerOf = (r: SubscriptionRow) => r.cost_center ?? (r.source === 'coding sessions' || r.category === 'development' ? 'rnd' : 'runtime')
const hitRate = (rs: SubscriptionRow[]) => {
  const read = rs.reduce((s, r) => s + r.cache_read, 0)
  const all = read + rs.reduce((s, r) => s + r.tokens_in + r.cache_write, 0)
  return all ? read / all : null
}
const acctLabel = (a: string) => (a === '?' ? 'Unknown account' : `Account ${a}`)
// "CollectLabs/infra": repo names repeat across orgs, so keep a short org.
const repoName = (p: string) => {
  if (!p.includes('/')) return p
  const [org, repo] = p.split('/')
  return repo === 'futuregadgetlabs-watchtower.github.io' ? 'watchtower' : `${org.replace(/^FG-|^FutureGadgetLabs-/, '')}/${repo}`
}

const toDate = (s: string) => new Date(s + 'T00:00:00Z')
const addDays = (s: string, n: number) => new Date(toDate(s).getTime() + n * 864e5).toISOString().slice(0, 10)
const mondayOf = (s: string) => addDays(s, -((toDate(s).getUTCDay() + 6) % 7))
const tokensOf = (r: SubscriptionRow, m: Measure) => r.tokens_in + r.tokens_out + r.cache_write + (m === 'all' ? r.cache_read : 0)
const pct = (u: number | null | undefined) => (u == null ? '—' : `${Math.round(u * 100)}%`)
const when = (epoch?: number | null) =>
  epoch ? new Date(epoch * 1000).toLocaleString('en-US', { weekday: 'short', hour: 'numeric', minute: '2-digit' }) : ''

function Meter({ label, value, resets }: { label: string; value: number | null | undefined; resets?: number | null }) {
  const v = value ?? 0
  const tone = v >= 0.9 ? 'bg-bad' : v >= 0.7 ? 'bg-warn' : 'bg-scan'
  return (
    <div>
      <div className="flex items-baseline justify-between text-xs">
        <span className="text-ink-2">{label}</span>
        <span className="font-mono text-ink tnum">{pct(value)}</span>
      </div>
      <div className="mt-1 h-2 overflow-hidden rounded-full bg-line" role="presentation">
        <div className={`h-full rounded-full ${tone}`} style={{ width: `${Math.min(100, v * 100)}%` }} />
      </div>
      {resets ? <div className="mt-1 text-[0.7rem] text-ink-3">resets {when(resets)}</div> : null}
    </div>
  )
}

export function Subscriptions() {
  const [group, setGroup] = useState<Group>('category')
  const [measure, setMeasure] = useState<Measure>('fresh')
  const [range, setRange] = useState<Range>('28')
  const [grain, setGrain] = useState<'day' | 'week'>('day')
  const [window5h, setWindow5h] = useState<'five_hour' | 'seven_day'>('seven_day')
  const [account, setAccount] = useState('all')

  const days = subscriptions.days
  const last = days.at(-1)?.date ?? new Date().toISOString().slice(0, 10)
  const start = range === 'all' ? (days[0]?.date ?? last) : addDays(last, -Number(range) + 1)
  const rows = useMemo(
    () =>
      days
        .filter((d) => d.date >= start)
        .flatMap((d) => d.rows.filter((r) => account === 'all' || r.account === account).map((r) => ({ ...r, date: d.date }))),
    [start, account, days],
  )

  // Latest meter per account, plus its history for the chart.
  const latest = new Map<string, (typeof subscriptions.meter)[number]>()
  for (const m of subscriptions.meter) latest.set(m.account, m)
  const meterSeries = useMemo(() => {
    const byT = new Map<string, Record<string, number | string>>()
    for (const m of subscriptions.meter) {
      const v = m[window5h]
      if (v == null) continue
      const t = m.t.slice(0, 13) // one point per hour
      const row = byT.get(t) ?? { t }
      row[m.account] = Math.round(v * 1000) / 10
      byT.set(t, row)
    }
    return [...byT.values()].sort((a, b) => String(a.t).localeCompare(String(b.t)))
  }, [window5h])

  // Series for the token chart.
  const keyOf = (r: SubscriptionRow) =>
    group === 'category' ? r.category : group === 'center' ? centerOf(r) : group === 'account' ? r.account : r.project
  const totals = new Map<string, number>()
  for (const r of rows) totals.set(keyOf(r), (totals.get(keyOf(r)) ?? 0) + tokensOf(r, measure))
  const series =
    group === 'category'
      ? CAT.map((c) => ({ key: c.key, label: c.label, color: c.color }))
      : group === 'center'
        ? CENTER.map((c) => ({ key: c.key, label: c.label, color: c.color }))
      : group === 'account'
        ? [...totals.keys()].sort().map((a) => ({ key: a, label: acctLabel(a), color: ACCT[a] ?? '#7d8a99' }))
        : [...totals.entries()]
            .sort((a, b) => b[1] - a[1])
            .slice(0, 7)
            .map(([k], i) => ({ key: k, label: repoName(k), color: SERIES[i % SERIES.length] }))
  const shown = new Set(series.map((s) => s.key))
  const bucketOf = (d: string) => (grain === 'week' ? mondayOf(d) : d)
  const chart = useMemo(() => {
    const out = new Map<string, Record<string, number | string>>()
    for (let d = bucketOf(start); d <= last; d = addDays(d, grain === 'week' ? 7 : 1)) {
      const row: Record<string, number | string> = { at: d, Other: 0 }
      for (const s of series) row[s.key] = 0
      out.set(d, row)
    }
    for (const r of rows) {
      const row = out.get(bucketOf(r.date))
      if (!row) continue
      const k = shown.has(keyOf(r)) ? keyOf(r) : 'Other'
      row[k] = (row[k] as number) + tokensOf(r, measure)
    }
    return [...out.values()]
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [rows, group, measure, grain, start, last])
  const hasOther = chart.some((r) => (r.Other as number) > 0)

  // Per-project table and top purposes.
  const projects = new Map<string, { development: number; workflow: number; maintenance: number; jobs: number; sessions: number; rows: SubscriptionRow[] }>()
  const purposes = new Map<string, { project: string; purpose: string; category: string; tokens: number; jobs: number }>()
  let total = 0
  for (const r of rows) {
    const t = tokensOf(r, measure)
    total += t
    const p = projects.get(r.project) ?? { development: 0, workflow: 0, maintenance: 0, jobs: 0, sessions: 0, rows: [] }
    p[r.category as 'development'] += t
    p.rows.push(r)
    p.jobs += r.jobs
    p.sessions += r.sessions
    projects.set(r.project, p)
    if (r.source !== 'coding sessions') {
      const k = `${r.project}|${r.purpose}`
      const q = purposes.get(k) ?? { project: r.project, purpose: r.purpose, category: r.category, tokens: 0, jobs: 0 }
      q.tokens += t
      q.jobs += r.jobs
      purposes.set(k, q)
    }
  }
  const rnd = rows.filter((r) => centerOf(r) === 'rnd').reduce((s, r) => s + tokensOf(r, measure), 0)
  const rndFresh = rows.filter((r) => centerOf(r) === 'rnd').reduce((s, r) => s + tokensOf(r, 'fresh'), 0)
  const hit = hitRate(rows)
  // Engineering hours delivered over the same days (all repos: R&D tokens are compared with all shipped work).
  let engHours = 0
  let engSets = 0
  let engJudged = 0
  for (const d of velocity.days) {
    if (d.date < start || d.date > last) continue
    for (const m of Object.values(d.by_project)) {
      engHours += m.senior ?? 0
      engSets += m.sets ?? 0
      engJudged += m.judged ?? 0
    }
  }
  const engCoverage = engSets ? engJudged / engSets : 0
  const projRows = [...projects.entries()].sort(
    (a, b) => b[1].development + b[1].workflow + b[1].maintenance - (a[1].development + a[1].workflow + a[1].maintenance),
  )
  const byCat = CAT.map((c) => ({ ...c, v: projRows.reduce((s, [, p]) => s + p[c.key as 'development'], 0) }))
  const unknownShare = total ? rows.filter((r) => r.account === '?').reduce((s, r) => s + tokensOf(r, measure), 0) / total : 0
  const jobsSeen = rows.some((r) => r.source === 'worker jobs')

  return (
    <div className="space-y-5">
      <div className="grid gap-3 md:grid-cols-3">
        {subscriptions.accounts.map((a) => {
          const m = latest.get(a.label)
          return (
            <section key={a.label} className="rounded-xl border border-line bg-panel/85 px-4 py-3">
              <div className="flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="h-2.5 w-2.5 rounded-[2px]" style={{ background: ACCT[a.label] ?? '#7d8a99' }} aria-hidden />
                  <span className="font-display text-lg font-semibold">Account {a.label}</span>
                </div>
                {m?.status && m.status !== 'allowed' && (
                  <span className="rounded-md border border-warn/40 bg-warn/8 px-2 py-0.5 font-mono text-[0.65rem] text-warn">
                    {m.status.replace('allowed_', '').toUpperCase()}
                  </span>
                )}
              </div>
              <div className="mt-0.5 text-xs text-ink-3">
                {a.role} · read via {a.probe_host}
              </div>
              <div className="mt-3 space-y-3">
                <Meter label="5-hour window" value={m?.five_hour} resets={m?.five_hour_resets} />
                <Meter label="7-day window" value={m?.seven_day} resets={m?.seven_day_resets} />
              </div>
              <div className="mt-2 text-[0.7rem] text-ink-3">{m ? `as of ${new Date(m.t).toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })}` : 'no reading yet'}</div>
            </section>
          )
        })}
      </div>

      <Panel
        kicker="each account's own meter, all use included"
        title="Subscription utilization over time"
        right={
          <Segmented
            label="Window"
            value={window5h}
            onChange={setWindow5h}
            options={[
              { value: 'five_hour', label: '5-hour' },
              { value: 'seven_day', label: '7-day' },
            ]}
          />
        }
      >
        <Legend items={subscriptions.accounts.map((a) => ({ label: `Account ${a.label}`, color: ACCT[a.label] ?? '#7d8a99' }))} />
        <div className="mt-3 h-[220px]">
          {meterSeries.length > 1 ? (
            <ResponsiveContainer width="100%" height="100%">
              <LineChart data={meterSeries} margin={{ top: 8, right: 8, left: -12, bottom: 0 }}>
                <CartesianGrid {...gridProps} />
                <XAxis dataKey="t" {...axisProps} tickFormatter={(t) => shortDate(String(t).slice(0, 10))} minTickGap={24} />
                <YAxis {...axisProps} domain={[0, 100]} tickFormatter={(v) => `${v}%`} width={44} />
                <Tooltip content={<ChartTooltip fmt={(v) => `${v}%`} labelFmt={(l) => `${String(l).slice(0, 10)} ${String(l).slice(11)}:00 UTC`} />} />
                {subscriptions.accounts.map((a) => (
                  <Line key={a.label} dataKey={a.label} name={`Account ${a.label}`} stroke={ACCT[a.label] ?? '#7d8a99'} dot={false} strokeWidth={2} connectNulls isAnimationActive={false} />
                ))}
              </LineChart>
            </ResponsiveContainer>
          ) : (
            <p className="py-16 text-center text-xs text-ink-3">Readings start {latest.size ? 'now' : 'on the next collector run'}: one per account per hour.</p>
          )}
        </div>
      </Panel>

      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label={measure === 'fresh' ? 'Fresh tokens' : 'All tokens'} value={compact(total)} sub={measure === 'fresh' ? 'input + output + cache writes' : 'including cache reads'} />
        <Stat label="R&D" value={total ? `${Math.round((rnd / total) * 100)}%` : '—'} sub={`${compact(rnd)} tokens · building + maintaining`} />
        <Stat label="Runtime" value={total ? `${Math.round(((total - rnd) / total) * 100)}%` : '—'} sub={`${compact(total - rnd)} tokens · operating cost`} />
        <Stat label="Cache hit rate" value={hit == null ? '—' : `${Math.round(hit * 100)}%`} sub="of input served from the prompt cache" />
      </div>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        {byCat.map((c) => (
          <Stat key={c.key} label={c.label} value={total ? `${Math.round((c.v / total) * 100)}%` : '—'} sub={`${compact(c.v)} tokens`} />
        ))}
        <Stat
          label="R&D tokens per eng. hour"
          value={engHours ? compact(rndFresh / engHours) : '—'}
          sub={engHours ? `fresh R&D tokens ÷ ${engHours.toFixed(0)} engineering hours${engCoverage < 0.95 ? ` · ${Math.round(engCoverage * 100)}% judged` : ''}` : 'needs judged change sets'}
        />
      </div>

      <Panel
        kicker={`${range === 'all' ? 'all time' : `last ${Number(range) / 7} weeks`} · ${grain === 'week' ? 'weeks start Monday' : 'by day'}`}
        title={`Tokens per ${grain}, by ${group}`}
        right={
          <div className="flex flex-wrap items-center gap-2">
            <Select
              label="Account"
              value={account}
              onChange={setAccount}
              options={[{ value: 'all', label: 'All' }, ...['A', 'B', 'C', '?'].map((a) => ({ value: a, label: acctLabel(a) }))]}
            />
            <Segmented label="Group" value={group} onChange={setGroup} options={[{ value: 'category', label: 'Category' }, { value: 'center', label: 'R&D / runtime' }, { value: 'project', label: 'Project' }, { value: 'account', label: 'Account' }]} />
            <Segmented label="Measure" value={measure} onChange={setMeasure} options={[{ value: 'fresh', label: 'Fresh' }, { value: 'all', label: '+ cache reads' }]} />
            <Segmented label="Grain" value={grain} onChange={setGrain} options={[{ value: 'day', label: 'Day' }, { value: 'week', label: 'Week' }]} />
            <Segmented label="Range" value={range} onChange={setRange} options={[{ value: '28', label: '4W' }, { value: '84', label: '12W' }, { value: 'all', label: 'All' }]} />
          </div>
        }
      >
        <Legend items={[...series.map((s) => ({ label: s.label, color: s.color })), ...(hasOther ? [{ label: 'Other', color: '#6b7a90' }] : [])]} />
        <div className="mt-3 h-[300px]">
          <ResponsiveContainer width="100%" height="100%">
            <BarChart data={chart} margin={{ top: 8, right: 8, left: -12, bottom: 0 }} barCategoryGap={grain === 'day' ? '12%' : '22%'}>
              <CartesianGrid {...gridProps} />
              <XAxis dataKey="at" {...axisProps} tickFormatter={shortDate} minTickGap={16} />
              <YAxis {...axisProps} tickFormatter={(v) => compact(Number(v))} width={52} />
              <Tooltip cursor={{ fill: 'rgb(255 255 255 / 0.04)' }} content={<ChartTooltip fmt={(v) => compact(v)} labelFmt={(l) => (grain === 'week' ? `Week of ${shortDate(String(l))}` : shortDate(String(l)))} total />} />
              {[...series, ...(hasOther ? [{ key: 'Other', label: 'Other', color: '#6b7a90' }] : [])].map((s, i, all) => (
                <RBar key={s.key} dataKey={s.key} name={s.label} stackId="t" fill={s.color} radius={i === all.length - 1 ? [3, 3, 0, 0] : 0} isAnimationActive={false} />
              ))}
            </BarChart>
          </ResponsiveContainer>
        </div>
      </Panel>

      <div className="grid gap-5 xl:grid-cols-[1fr_420px]">
        <Panel pad={false} title="By project" kicker="share of the tokens Watchtower can attribute">
          <div className="max-h-[480px] overflow-auto">
            <table className="w-full text-sm">
              <thead className="sticky top-0 bg-panel">
                <tr className="border-b border-line text-left">
                  {['Project', 'Building', 'Running', 'Maintaining', 'Share', 'Cache hit', 'Jobs', 'Sessions'].map((h) => (
                    <th key={h} className="label whitespace-nowrap px-4 py-2 font-normal">{h}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {projRows.map(([p, v]) => {
                  const t = v.development + v.workflow + v.maintenance
                  return (
                    <tr key={p} className="border-b border-line/70 last:border-0 hover:bg-panel-2/60">
                      <td className="px-4 py-2 font-mono text-xs" title={p}>{repoName(p)}</td>
                      <td className="px-4 py-2 font-mono text-xs text-ink-2 tnum">{v.development ? compact(v.development) : '—'}</td>
                      <td className="px-4 py-2 font-mono text-xs text-ink-2 tnum">{v.workflow ? compact(v.workflow) : '—'}</td>
                      <td className="px-4 py-2 font-mono text-xs text-ink-2 tnum">{v.maintenance ? compact(v.maintenance) : '—'}</td>
                      <td className="px-4 py-2 font-mono text-xs tnum">{total ? `${((t / total) * 100).toFixed(t / total < 0.1 ? 1 : 0)}%` : '—'}</td>
                      <td className="px-4 py-2 font-mono text-xs text-ink-2 tnum">{(() => { const h = hitRate(v.rows); return h == null ? '—' : `${Math.round(h * 100)}%` })()}</td>
                      <td className="px-4 py-2 font-mono text-xs text-ink-2 tnum">{v.jobs ? num(v.jobs) : '—'}</td>
                      <td className="px-4 py-2 font-mono text-xs text-ink-2 tnum">{v.sessions ? num(v.sessions) : '—'}</td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        </Panel>
        <Panel title="Top job purposes" kicker="worker jobs, factories and the judge">
          {purposes.size ? (
            <ul className="space-y-2 text-sm">
              {[...purposes.values()].sort((a, b) => b.tokens - a.tokens).slice(0, 10).map((q) => (
                <li key={`${q.project}|${q.purpose}`} className="flex items-baseline justify-between gap-3">
                  <span className="min-w-0 truncate">
                    <span className="font-mono text-xs">{q.purpose}</span>
                    <span className="ml-2 text-xs text-ink-3">{repoName(q.project)} · {q.category}</span>
                  </span>
                  <span className="shrink-0 font-mono text-xs text-ink-2 tnum">{compact(q.tokens)}{q.jobs ? ` · ${num(q.jobs)} jobs` : ''}</span>
                </li>
              ))}
            </ul>
          ) : (
            <p className="text-xs text-ink-3">No job purposes yet.</p>
          )}
          {!jobsSeen && (
            <p className="mt-3 text-xs text-ink-3">
              Worker jobs appear here once the workers write the job ledger from the AI jobs contract. Until then, only the judge and
              older transcript-keeping app runs show.
            </p>
          )}
        </Panel>
      </div>

      <div className="space-y-1.5 text-xs text-ink-3">
        {unknownShare > 0.01 && (
          <p>
            {Math.round(unknownShare * 100)}% of tokens in this range are on an unknown account: account tracking started Dec 7, 2026,
            so earlier usage can't be tied to a subscription.
          </p>
        )}
        <p>{subscriptions.method.meter}</p>
        <p>{subscriptions.method.tokens}</p>
        <p>{subscriptions.method.categories}</p>
        {subscriptions.method.cost_centers && <p>{subscriptions.method.cost_centers}</p>}
        {subscriptions.method.cache_hit && <p>{subscriptions.method.cache_hit}</p>}
      </div>
    </div>
  )
}
