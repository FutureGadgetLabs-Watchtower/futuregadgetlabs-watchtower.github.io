import { useState } from 'react'
import { subscriptions } from '../data'
import { compact, num, shortDate } from '../lib/format'
import type { EfficiencySuggestion } from '../types'
import { Panel, Segmented, Stat } from '../components/ui'

const SEV: Record<EfficiencySuggestion['severity'], { label: string; cls: string }> = {
  high: { label: 'HIGH', cls: 'border-bad/60 text-bad' },
  medium: { label: 'MEDIUM', cls: 'border-warn/60 text-warn' },
  low: { label: 'LOW', cls: 'border-line-2 text-ink-3' },
}
const pct = (x: number, digits = 0) => `${(x * 100).toFixed(digits)}%`

function SuggestionCard({ s }: { s: EfficiencySuggestion }) {
  const sev = SEV[s.severity]
  return (
    <li className="rounded-xl border border-line bg-panel/85 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex items-start gap-2">
          <span className={`mt-0.5 shrink-0 rounded-md border px-1.5 py-0.5 font-mono text-[0.62rem] font-semibold tracking-[0.12em] ${sev.cls}`}>
            {sev.label}
          </span>
          <h3 className="text-sm font-semibold text-ink">{s.title}</h3>
        </div>
        {s.saving_share != null && (
          <span className="font-mono text-xs text-scan tnum" title="Estimated share of this window's weighted load saved">
            saves ≈{pct(s.saving_share, s.saving_share < 0.01 ? 1 : 0)}
          </span>
        )}
      </div>
      <p className="mt-2 text-sm text-ink-2">{s.detail}</p>
      <p className="mt-1.5 text-sm text-ink">
        <span className="label mr-1.5">Try</span>
        {s.action}
      </p>
    </li>
  )
}

export function Suggestions() {
  const eff = subscriptions.efficiency
  const [sev, setSev] = useState<'all' | 'high'>('all')
  if (!eff || !eff.purposes.length) {
    return (
      <p className="py-10 text-center text-sm text-ink-3">
        No worker-job data in the review window yet. Suggestions appear once the collector has read the worker ledgers.
      </p>
    )
  }
  const shown = eff.suggestions.filter((s) => sev === 'all' || s.severity === 'high')
  const savable = eff.suggestions.reduce((a, s) => a + (s.saving_share ?? 0), 0)
  const top = eff.purposes[0]
  return (
    <div className="space-y-5">
      <p className="max-w-3xl text-sm text-ink-2">
        A review of how the apps' AI jobs use the subscriptions, {shortDate(eff.from)} – {shortDate(eff.to)} (last {eff.window_days} days),
        with fixed rules that point at the cheapest wins. Weighted load estimates how heavily a job counts against the limits.
      </p>
      <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
        <Stat label="Jobs" value={num(eff.totals.jobs)} sub={`${num(Math.round(eff.totals.jobs / eff.window_days))} a day`} />
        <Stat label="Weighted load" value={compact(eff.totals.load)} sub="Haiku-input-token equivalents" />
        <Stat label="Biggest load" value={pct(top.load_share)} sub={`${top.source} · ${top.purpose}`} />
        <Stat
          label="Open-weight share"
          value={pct(eff.totals.open_weight_share, 1)}
          sub={savable ? `rules below estimate up to ≈${pct(Math.min(savable, 1))} of load is savable` : 'of jobs ran off-subscription'}
        />
      </div>

      <Panel
        title="Suggestions"
        kicker={`${eff.suggestions.length} found`}
        right={
          <Segmented
            label="Severity"
            value={sev}
            onChange={setSev}
            options={[
              { value: 'all', label: 'All' },
              { value: 'high', label: 'High only' },
            ]}
          />
        }
      >
        {shown.length ? (
          <ul className="space-y-3">
            {shown.map((s, i) => (
              <SuggestionCard key={`${s.rule}-${s.source}-${s.purpose}-${i}`} s={s} />
            ))}
          </ul>
        ) : (
          <p className="text-sm text-ink-3">Nothing to suggest at this severity.</p>
        )}
        <p className="mt-3 text-xs text-ink-3">
          Savings are rough and overlap (two suggestions for the same job can't both save their full share).
        </p>
      </Panel>

      <Panel title="Job purposes" kicker="what each kind of job costs" pad={false}>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-panel">
              <tr className="border-b border-line text-left">
                {['App · purpose', 'Model', 'Jobs/day', 'Peak', 'Expected', 'Turns', 'Images', 'Output/job', 'Fresh in/job', 'Load', 'OK', 'Dupes'].map((h) => (
                  <th key={h} className="label whitespace-nowrap px-3 py-2 font-normal">{h}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {eff.purposes.map((p) => {
                const over = p.expected_per_day != null && p.peak_day > 2 * p.expected_per_day
                return (
                  <tr key={`${p.source}/${p.purpose}`} className="border-b border-line/60 last:border-0">
                    <td className="whitespace-nowrap px-3 py-1.5 text-ink">
                      {p.source} <span className="text-ink-3">·</span> {p.purpose}
                    </td>
                    <td className="whitespace-nowrap px-3 py-1.5 font-mono text-xs text-ink-2">
                      {p.open_weight_share >= 0.5 ? 'open-weight' : p.model}
                      {p.effort && p.open_weight_share < 0.5 ? `/${p.effort}` : ''}
                    </td>
                    <td className="px-3 py-1.5 font-mono tnum">{p.per_day}</td>
                    <td className={`px-3 py-1.5 font-mono tnum ${over ? 'text-bad' : ''}`}>{p.peak_day}</td>
                    <td className="px-3 py-1.5 font-mono tnum text-ink-3">{p.expected_per_day ?? '—'}</td>
                    <td className="px-3 py-1.5 font-mono tnum">{p.avg_turns}</td>
                    <td className="px-3 py-1.5 font-mono tnum">{p.avg_images || '—'}</td>
                    <td className="px-3 py-1.5 font-mono tnum">{compact(p.avg_output)}</td>
                    <td className="px-3 py-1.5 font-mono tnum">{compact(p.avg_input + p.avg_cache_write)}</td>
                    <td className="px-3 py-1.5 font-mono tnum">{pct(p.load_share, p.load_share < 0.01 ? 1 : 0)}</td>
                    <td className="px-3 py-1.5 font-mono tnum">{pct(p.ok / p.jobs)}</td>
                    <td className="px-3 py-1.5 font-mono tnum" title="identical inputs among fingerprinted jobs">
                      {p.hashed ? pct((p.duplicates ?? 0) / p.hashed) : '—'}
                    </td>
                  </tr>
                )
              })}
            </tbody>
          </table>
        </div>
      </Panel>
      <p className="max-w-3xl text-xs text-ink-3">{eff.method}</p>
    </div>
  )
}
