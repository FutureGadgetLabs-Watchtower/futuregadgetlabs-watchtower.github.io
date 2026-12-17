import { useMemo, useState } from 'react'
import { Bar as RBar, BarChart, CartesianGrid, ComposedChart, Line, ResponsiveContainer, Tooltip, XAxis, YAxis } from 'recharts'
import { factory } from '../data'
import { compact, num, shortDate, timeAgo } from '../lib/format'
import {
  dailyByRole,
  fmtHours,
  fmtPct,
  fmtUsd,
  ledgerState,
  monthLabel,
  monthlySeries,
  monthOf,
  monthTotals,
  requestRows,
  safeLink,
  type DailyRow,
} from '../lib/factory'
import type { FactorySuite } from '../types'
import { axisProps, ChartTooltip, gridProps, Legend, SERIES } from '../components/charts'
import { PageHead, Panel, Select, Stat, StatusBadge } from '../components/ui'

const METHOD_ORDER = ['api_usd', 'delivered_hours', 'rework', 'first_pass', 'owner_touches', 'phases', 'timezone']
const METHOD_LABEL: Record<string, string> = {
  api_usd: 'API $',
  delivered_hours: 'Delivered hours',
  rework: 'Rework',
  first_pass: 'First pass',
  owner_touches: 'Owner touches',
  phases: 'Phases',
  timezone: 'Timezone',
}
const OTHER = '#6b7a90'
const roleColor = (i: number) => SERIES[i] ?? OTHER

function Badge({ tone, glyph, label }: { tone: 'ok' | 'bad'; glyph: string; label: string }) {
  const cls = tone === 'ok' ? 'border-ok/35 bg-ok/8 text-ok' : 'border-bad/40 bg-bad/8 text-bad'
  return (
    <span className={`inline-flex items-center gap-1.5 rounded-md border px-2 py-0.5 font-mono text-[0.68rem] font-semibold tracking-[0.12em] ${cls}`}>
      <span aria-hidden>{glyph}</span>
      {label}
    </span>
  )
}

function SuiteCard({ s, now }: { s: FactorySuite; now: number }) {
  const state = ledgerState(s, now)
  return (
    <section className="rounded-xl border border-line bg-panel/85 px-4 py-3">
      <div className="flex items-center justify-between gap-2">
        <span className="font-display text-lg font-semibold">{s.suite}</span>
        {state === 'missing' ? (
          <Badge tone="bad" glyph="■" label="MISSING" />
        ) : state === 'stale' ? (
          <StatusBadge status="STALE" />
        ) : (
          <Badge tone="ok" glyph="●" label="OK" />
        )}
      </div>
      <div className="mt-1 text-xs text-ink-3">
        {state === 'missing' ? (
          <span className="text-bad">{s.error ?? 'ledger unavailable'} · left out of the totals</span>
        ) : (
          <>
            ledger {s.generated_at ? timeAgo(s.generated_at, now) : '—'}
            {s.engine ? ` · engine ${s.engine}` : ''}
            {s.titles ? ' · titles public' : ' · titles hidden'}
          </>
        )}
      </div>
    </section>
  )
}

type TipItem = { dataKey?: string | number; color?: string; payload?: DailyRow }
function RoleTooltip({ active, payload, label, roles }: { active?: boolean; payload?: TipItem[]; label?: string | number; roles: string[] }) {
  if (!active || !payload?.length) return null
  const row = payload[0].payload
  if (!row) return null
  const shown = roles.filter((r) => (row[`${r}|runs`] as number) > 0)
  const total = shown.reduce((a, r) => a + (row[r] as number), 0)
  return (
    <div className="min-w-56 rounded-lg border border-line-2 bg-panel/95 px-3 py-2 text-xs shadow-xl">
      <div className="mb-1.5 font-mono text-ink-2">{label != null ? shortDate(String(label)) : ''} UTC</div>
      {shown.map((r) => (
        <div key={r} className="py-0.5">
          <div className="flex items-center justify-between gap-4">
            <span className="flex items-center gap-1.5 text-ink-2">
              <span className="h-2 w-2 rounded-[2px]" style={{ background: roleColor(roles.indexOf(r)) }} />
              {r}
            </span>
            <span className="font-mono text-ink tnum">{fmtUsd(row[r] as number)}</span>
          </div>
          <div className="pl-3.5 font-mono text-[0.68rem] text-ink-3 tnum">
            {num(row[`${r}|runs`] as number)} runs · {compact(row[`${r}|fresh`] as number)} fresh · {compact(row[`${r}|cache`] as number)} cache reads
          </div>
        </div>
      ))}
      {shown.length > 1 && (
        <div className="mt-1 flex justify-between border-t border-line pt-1 text-ink-2">
          <span>Total</span>
          <span className="font-mono text-ink tnum">{fmtUsd(total)}</span>
        </div>
      )}
    </div>
  )
}

export function Factory({ now }: { now: number }) {
  const suites = factory.suites
  const [sel, setSel] = useState('all')
  const month = monthOf(now)
  const k = useMemo(() => monthTotals(suites, sel, month), [suites, sel, month])
  const series = useMemo(() => monthlySeries(suites, sel).map((p) => ({ ...p, reworkPct: p.reworkShare == null ? null : p.reworkShare * 100 })), [suites, sel])
  const daily = useMemo(() => dailyByRole(suites, sel), [suites, sel])
  const reqs = useMemo(() => requestRows(suites, sel), [suites, sel])
  const shownSuites = sel === 'all' ? suites : suites.filter((s) => s.suite === sel)
  const methodKeys = [...METHOD_ORDER.filter((m) => factory.method[m]), ...Object.keys(factory.method).filter((m) => !METHOD_ORDER.includes(m))]

  return (
    <div>
      <PageHead code="06" title="Software factory ledger">
        What each suite's software factory delivered and what its model runs would have cost, read from the ledger each factory
        publishes nightly to its HQ repo. Months and days are UTC.
      </PageHead>

      {!suites.length ? (
        <Panel>
          <p className="py-10 text-center text-sm text-ink-3">No factory ledgers configured yet.</p>
        </Panel>
      ) : (
        <div className="space-y-5">
          <div className="flex flex-wrap items-center gap-3">
            <Select
              label="Suite"
              value={sel}
              onChange={setSel}
              options={[{ value: 'all', label: 'All suites' }, ...suites.map((s) => ({ value: s.suite, label: s.suite }))]}
            />
          </div>

          <div className="grid gap-3 md:grid-cols-2 xl:grid-cols-3">
            {shownSuites.map((s) => (
              <SuiteCard key={s.suite} s={s} now={now} />
            ))}
          </div>

          <div>
            <div className="label mb-2">{monthLabel(month)} · UTC month to date</div>
            <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
              <Stat label="Merged" value={num(k.merged)} sub="requests merged this month" />
              <Stat label="Delivered est. hours" value={fmtHours(k.hours)} sub="hand-work estimate of merged requests" />
              <Stat label="API-equivalent $" value={fmtUsd(k.apiUsd)} sub="a yardstick, not a bill" />
              <Stat label="$ per delivered hour" value={fmtUsd(k.usdPerHour)} sub={sel === 'all' ? 'total $ ÷ total hours' : 'the month as published'} />
              <Stat label="Rework share" value={fmtPct(k.reworkShare)} sub="of API $" />
              <Stat label="First-pass rate" value={fmtPct(k.firstPassRate)} sub="merged with no fix round or revision" />
              <Stat label="Median lead time" value={k.medianLead == null ? '—' : `${fmtHours(k.medianLead)} h`} sub="request → merged" />
              <Stat label="Owner touches" value={k.ownerTouches == null ? '—' : num(k.ownerTouches)} sub="times a person had to act" />
            </div>
          </div>

          <div className="grid gap-5 xl:grid-cols-2">
            <Panel kicker="by month" title="Delivered hours and API $">
              <Legend items={[{ label: 'Delivered est. hours', color: SERIES[0] }, { label: 'API-equivalent $', color: SERIES[1] }]} />
              <div className="mt-3 h-[240px]">
                {series.length ? (
                  <ResponsiveContainer width="100%" height="100%">
                    <ComposedChart data={series} margin={{ top: 8, right: 0, left: -12, bottom: 0 }}>
                      <CartesianGrid {...gridProps} />
                      <XAxis dataKey="month" {...axisProps} tickFormatter={(m) => monthLabel(String(m))} />
                      <YAxis yAxisId="h" {...axisProps} width={44} tickFormatter={(v) => `${v}h`} />
                      <YAxis yAxisId="usd" orientation="right" {...axisProps} width={52} tickFormatter={(v) => `$${compact(Number(v))}`} />
                      <Tooltip
                        cursor={{ fill: 'rgb(255 255 255 / 0.04)' }}
                        content={<ChartTooltip fmt={(v) => (Number.isInteger(v) ? String(v) : v.toFixed(2))} labelFmt={(l) => monthLabel(String(l))} />}
                      />
                      <RBar yAxisId="h" dataKey="hours" name="Delivered est. hours" fill={SERIES[0]} radius={[3, 3, 0, 0]} isAnimationActive={false} />
                      <Line yAxisId="usd" dataKey="apiUsd" name="API-equivalent $" stroke={SERIES[1]} strokeWidth={2} dot isAnimationActive={false} />
                    </ComposedChart>
                  </ResponsiveContainer>
                ) : (
                  <p className="py-16 text-center text-xs text-ink-3">No months yet.</p>
                )}
              </div>
            </Panel>
            <Panel kicker="share of API $ spent on fix rounds, revisions and rework requests" title="Rework share by month">
              <div className="h-[262px]">
                {series.length ? (
                  <ResponsiveContainer width="100%" height="100%">
                    <BarChart data={series} margin={{ top: 8, right: 8, left: -12, bottom: 0 }}>
                      <CartesianGrid {...gridProps} />
                      <XAxis dataKey="month" {...axisProps} tickFormatter={(m) => monthLabel(String(m))} />
                      <YAxis {...axisProps} width={44} domain={[0, 'auto']} tickFormatter={(v) => `${v}%`} />
                      <Tooltip
                        cursor={{ fill: 'rgb(255 255 255 / 0.04)' }}
                        content={<ChartTooltip fmt={(v) => `${Math.round(v)}%`} labelFmt={(l) => monthLabel(String(l))} />}
                      />
                      <RBar dataKey="reworkPct" name="Rework share" fill={SERIES[3]} radius={[3, 3, 0, 0]} isAnimationActive={false} />
                    </BarChart>
                  </ResponsiveContainer>
                ) : (
                  <p className="py-16 text-center text-xs text-ink-3">No months yet.</p>
                )}
              </div>
            </Panel>
          </div>

          <Panel kicker={`last ${daily.rows.length} days with runs · UTC`} title="Daily API $ by role">
            <Legend items={daily.roles.map((r, i) => ({ label: r, color: roleColor(i) }))} />
            <div className="mt-3 h-[280px]">
              {daily.rows.length ? (
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart data={daily.rows} margin={{ top: 8, right: 8, left: -12, bottom: 0 }} barCategoryGap="12%">
                    <CartesianGrid {...gridProps} />
                    <XAxis dataKey="date" {...axisProps} tickFormatter={shortDate} minTickGap={16} />
                    <YAxis {...axisProps} width={52} tickFormatter={(v) => `$${compact(Number(v))}`} />
                    <Tooltip cursor={{ fill: 'rgb(255 255 255 / 0.04)' }} content={<RoleTooltip roles={daily.roles} />} />
                    {daily.roles.map((r, i) => (
                      <RBar key={r} dataKey={r} name={r} stackId="r" fill={roleColor(i)} radius={i === daily.roles.length - 1 ? [3, 3, 0, 0] : 0} isAnimationActive={false} />
                    ))}
                  </BarChart>
                </ResponsiveContainer>
              ) : (
                <p className="py-16 text-center text-xs text-ink-3">No role runs yet.</p>
              )}
            </div>
          </Panel>

          <Panel pad={false} kicker="newest first" title={`Requests (${num(reqs.length)})`}>
            <div className="max-h-[560px] overflow-auto">
              <table className="w-full text-sm">
                <thead className="sticky top-0 bg-panel">
                  <tr className="border-b border-line text-left">
                    {['Suite', 'Issue', 'Title', 'App', 'Kind', 'Status', 'Created', 'Merged', 'Delivered h', 'API $', 'Fix rounds', 'Revisions', 'First pass', 'Lead h', 'Owner touches'].map((h) => (
                      <th key={h} className="label whitespace-nowrap px-3 py-2 font-normal">
                        {h}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {reqs.map((r) => {
                    const href = safeLink(r, r.url)
                    return (
                      <tr key={`${r.suite}|${r.issue_repo}#${r.issue}`} className="border-b border-line/70 last:border-0 hover:bg-panel-2/60">
                        <td className="px-3 py-2 text-xs whitespace-nowrap">{r.suite}</td>
                        <td className="px-3 py-2 font-mono text-xs whitespace-nowrap text-ink-2">
                          {r.issue_repo}#{r.issue}
                        </td>
                        <td className="max-w-[320px] truncate px-3 py-2 text-xs" title={r.titles ? r.title : undefined}>
                          {!r.titles ? (
                            <span className="text-ink-3">hidden</span>
                          ) : href ? (
                            <a className="text-scan hover:underline" href={href} target="_blank" rel="noreferrer noopener">
                              {r.title ?? 'link'}
                            </a>
                          ) : (
                            (r.title ?? '')
                          )}
                        </td>
                        <td className="px-3 py-2 font-mono text-xs">{r.app}</td>
                        <td className="px-3 py-2 text-xs text-ink-2">{r.kind ?? '—'}</td>
                        <td className="px-3 py-2 text-xs">{r.status}</td>
                        <td className="px-3 py-2 font-mono text-xs whitespace-nowrap text-ink-2">{r.created_at ? shortDate(r.created_at) : '—'}</td>
                        <td className="px-3 py-2 font-mono text-xs whitespace-nowrap text-ink-2">{r.merged_at ? shortDate(r.merged_at) : '—'}</td>
                        <td className="px-3 py-2 font-mono text-xs tnum">{r.merged_at ? fmtHours(r.delivered_hours) : '—'}</td>
                        <td className="px-3 py-2 font-mono text-xs tnum">{fmtUsd(r.spend.api_usd)}</td>
                        <td className="px-3 py-2 font-mono text-xs tnum text-ink-2">{r.fix_rounds}</td>
                        <td className="px-3 py-2 font-mono text-xs tnum text-ink-2">{r.revisions}</td>
                        <td className="px-3 py-2 font-mono text-xs">{r.first_pass ? '✓' : '—'}</td>
                        <td className="px-3 py-2 font-mono text-xs tnum text-ink-2">{fmtHours(r.lead_hours)}</td>
                        <td className="px-3 py-2 font-mono text-xs tnum text-ink-2">{r.owner_touches ?? '—'}</td>
                      </tr>
                    )
                  })}
                </tbody>
              </table>
              {!reqs.length && <p className="py-10 text-center text-xs text-ink-3">No requests for this selection.</p>}
            </div>
          </Panel>
        </div>
      )}

      {methodKeys.length > 0 && (
        <div className="mt-5 space-y-1.5 text-xs text-ink-3">
          {methodKeys.map((m) => (
            <p key={m}>
              <span className="label mr-2">{METHOD_LABEL[m] ?? m}</span>
              {factory.method[m]}
            </p>
          ))}
          <p>
            A suite whose ledger is more than 48 hours old shows as STALE; one that couldn't be read this run shows as MISSING and is
            left out of the totals. Request titles and links appear only for suites whose titles are public.
          </p>
        </div>
      )}
    </div>
  )
}
