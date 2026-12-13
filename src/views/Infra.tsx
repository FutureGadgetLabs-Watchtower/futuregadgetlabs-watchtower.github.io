import { health } from '../data'
import { timeAgo } from '../lib/format'
import type { InfraHealth } from '../types'
import { Panel } from '../components/ui'

const bytes = (n?: number | null) => {
  if (n == null) return '—'
  const u = ['B', 'KB', 'MB', 'GB', 'TB']
  let i = 0
  let v = n
  while (v >= 1000 && i < u.length - 1) {
    v /= 1000
    i++
  }
  return `${v.toFixed(v >= 100 || i === 0 ? 0 : 1)} ${u[i]}`
}
const tone = (v: number | null | undefined, warn: number, crit: number) =>
  v == null ? 'text-ink-3' : v >= crit ? 'text-bad' : v >= warn ? 'text-warn' : 'text-ink'

function Gauge({ label, value, warn, crit }: { label: string; value: number | null | undefined; warn: number; crit: number }) {
  const v = value ?? 0
  const bar = v >= crit ? 'bg-bad' : v >= warn ? 'bg-warn' : 'bg-scan'
  return (
    <div>
      <div className="flex items-baseline justify-between text-xs">
        <span className="text-ink-2">{label}</span>
        <span className={`font-mono tnum ${tone(value, warn, crit)}`}>{value == null ? '—' : `${v.toFixed(0)}%`}</span>
      </div>
      <div className="relative mt-1 h-2 overflow-hidden rounded-full bg-line" role="presentation">
        <div className={`h-full rounded-full ${bar}`} style={{ width: `${Math.min(100, v)}%` }} />
        <div className="absolute inset-y-0 w-px bg-warn/70" style={{ left: `${warn}%` }} />
        <div className="absolute inset-y-0 w-px bg-bad/70" style={{ left: `${crit}%` }} />
      </div>
    </div>
  )
}

function Alerts({ infra }: { infra: InfraHealth }) {
  const a = infra.alerts ?? []
  return (
    <Panel title="Alerts" kicker={a.length ? `${a.filter((x) => x.level === 'critical').length} critical · ${a.length} total` : 'all clear'}>
      {a.length ? (
        <ul className="space-y-2">
          {a.map((x) => (
            <li key={x.id} className="flex items-start gap-2 text-sm">
              <span
                className={`mt-0.5 shrink-0 rounded-md border px-1.5 py-0.5 font-mono text-[0.62rem] font-semibold tracking-[0.12em] ${
                  x.level === 'critical' ? 'border-bad/60 text-bad' : 'border-warn/60 text-warn'
                }`}
              >
                {x.level === 'critical' ? 'CRIT' : 'WARN'}
              </span>
              <div>
                <div className="text-ink">{x.title}</div>
                {x.detail && <div className="text-xs text-ink-3">{x.detail}</div>}
              </div>
            </li>
          ))}
        </ul>
      ) : (
        <p className="text-sm text-ink-3">No storage, container, backup or service problems in the last collector run.</p>
      )}
      {infra.error && <p className="mt-2 text-xs text-bad">Infrastructure checks failed: {infra.error}</p>}
    </Panel>
  )
}

function Backups({ infra }: { infra: InfraHealth }) {
  const b = infra.backups ?? []
  if (!b.length) return null
  return (
    <Panel title="Backups">
      <div className="space-y-3">
        {b.map((x) => (
          <div key={x.id}>
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <span className="text-sm text-ink">{x.name}</span>
              <span className={`font-mono text-xs ${x.problem ? 'text-bad' : 'text-scan'}`}>
                {x.problem ? x.problem : `ok · ${x.at ? timeAgo(x.at, Date.now()) : '—'}`}
              </span>
            </div>
            <div className="mt-1 text-xs text-ink-3">
              last run {x.at ? new Date(x.at).toUTCString().replace(' GMT', ' UTC') : 'never'} · alert after {x.max_age_hours} h
            </div>
            {x.files.length > 0 && (
              <div className="mt-1 flex flex-wrap gap-x-4 font-mono text-xs text-ink-2">
                {x.files.map((f) => (
                  <span key={f.name}>
                    {f.name} <span className="tnum text-ink">{bytes(f.bytes)}</span>
                  </span>
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
    </Panel>
  )
}

function Storage({ infra }: { infra: InfraHealth }) {
  const pools = infra.thin_pools ?? []
  const st = (infra.storage ?? []).filter((s) => s.type !== 'lvmthin')
  if (!pools.length && !st.length) return null
  return (
    <Panel title="Storage" kicker="thin pools: warn 80% data / 70% meta, critical 90%">
      <div className="grid gap-4 md:grid-cols-2">
        {pools.map((p) => (
          <div key={`${p.node}-${p.pool}`} className="space-y-1.5">
            <div className="flex items-baseline justify-between text-sm">
              <span className="font-mono text-ink">
                {p.node} <span className="text-ink-3">{p.pool}</span>
              </span>
              <span className={`font-mono text-xs ${(p.overcommit ?? 0) > 1.2 ? 'text-warn' : 'text-ink-3'}`}>
                {p.size_gb} GB · {p.overcommit ? `${p.overcommit.toFixed(2)}× committed` : ''}
              </span>
            </div>
            <Gauge label="Data" value={p.data_pct} warn={80} crit={90} />
            <Gauge label="Metadata" value={p.meta_pct} warn={70} crit={90} />
          </div>
        ))}
      </div>
      {st.length > 0 && (
        <table className="mt-4 w-full text-sm">
          <tbody>
            {st.map((s) => (
              <tr key={`${s.node}-${s.storage}`} className="border-t border-line/60">
                <td className="py-1 font-mono text-xs text-ink-2">{s.node}</td>
                <td className="py-1 text-ink">
                  {s.storage} <span className="text-xs text-ink-3">{s.type}{s.shared ? ' · shared' : ''}</span>
                </td>
                <td className={`py-1 text-right font-mono text-xs ${s.status !== 'available' ? 'text-bad' : tone(s.used_pct, 80, 90)}`}>
                  {s.status !== 'available' ? s.status || 'unavailable' : s.used_pct == null ? '—' : `${s.used_pct.toFixed(0)}% of ${s.total_gb} GB`}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </Panel>
  )
}

function AppHosts({ infra }: { infra: InfraHealth }) {
  const hosts = infra.docker_hosts ?? []
  if (!hosts.length) return null
  return (
    <Panel title="App hosts" kicker="Docker and Postgres, from inside each container">
      <div className="space-y-3">
        {hosts.map((h) => (
          <div key={h.vmid} className="text-sm">
            <div className="flex flex-wrap items-baseline justify-between gap-2">
              <span className="text-ink">
                CT {h.vmid} <span className="text-ink-2">{h.name}</span>
              </span>
              <span className="font-mono text-xs text-ink-3">
                {h.containers} containers · images reclaimable {h.images_reclaimable || '—'} · dangling volumes {h.dangling_volumes ?? '—'}
              </span>
            </div>
            {h.problems.map((p) => (
              <div key={p.name} className="text-xs text-bad">
                {p.name}: {p.status}
              </div>
            ))}
            {h.postgres.map((p) => (
              <div key={p.name} className="mt-1 flex flex-wrap gap-x-4 font-mono text-xs text-ink-2">
                <span className={p.running && p.ready !== false ? 'text-scan' : 'text-bad'}>
                  postgres {p.name}: {p.running ? (p.ready === false ? 'not ready' : 'accepting connections') : 'down'}
                </span>
                <span className={p.core_files ? 'text-bad' : ''}>core dumps {p.core_files ?? '—'}</span>
                <span>WAL {bytes(p.wal_bytes)}</span>
                <span>databases {bytes(p.db_bytes)}</span>
              </div>
            ))}
          </div>
        ))}
      </div>
    </Panel>
  )
}

function Nodes({ infra }: { infra: InfraHealth }) {
  const nodes = infra.nodes ?? []
  if (!nodes.length) return null
  const tel = Object.fromEntries((infra.telemetry ?? []).map((t) => [t.node, t]))
  return (
    <Panel title="Proxmox nodes" pad={false}>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-line text-left">
              {['Node', 'CPU', 'Memory', 'Root', 'Guest memory', 'Guest cores', 'VG free', 'Telemetry', 'Up'].map((h) => (
                <th key={h} className="label whitespace-nowrap px-3 py-2 font-normal">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {nodes.map((n) => {
              const t = tel[n.node]
              return (
                <tr key={n.node} className="border-b border-line/60 last:border-0">
                  <td className={`px-3 py-1.5 font-mono ${n.status === 'online' ? 'text-ink' : 'text-bad'}`}>{n.node}</td>
                  <td className={`px-3 py-1.5 font-mono tnum ${tone(n.cpu_pct, 90, 101)}`}>{n.cpu_pct.toFixed(0)}% of {n.maxcpu}</td>
                  <td className={`px-3 py-1.5 font-mono tnum ${tone(n.mem_pct, 90, 101)}`}>{n.mem_pct.toFixed(0)}% of {n.mem_total_gb} GB</td>
                  <td className={`px-3 py-1.5 font-mono tnum ${tone(n.root_pct, 85, 95)}`}>{n.root_pct.toFixed(0)}%</td>
                  <td className={`px-3 py-1.5 font-mono tnum ${tone(n.guest_mem_alloc_pct, 100, 150)}`}>{n.guest_mem_alloc_pct}%</td>
                  <td className="px-3 py-1.5 font-mono tnum">{n.guest_cores_alloc} / {n.maxcpu}</td>
                  <td className="px-3 py-1.5 font-mono tnum text-ink-2">
                    {t ? t.volume_groups.map((v) => `${v.vg} ${v.free_gb} GB`).join(', ') || '—' : '—'}
                  </td>
                  <td className={`px-3 py-1.5 font-mono text-xs ${!t ? 'text-ink-3' : t.age_minutes > 15 ? 'text-warn' : 'text-ink-2'}`}>
                    {t ? `${Math.round(t.age_minutes)} min ago` : 'not installed'}
                  </td>
                  <td className="px-3 py-1.5 font-mono tnum text-ink-3">{n.uptime_days}d</td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </Panel>
  )
}

function Containers({ infra }: { infra: InfraHealth }) {
  const guests = infra.guests ?? []
  if (!guests.length) return null
  const tel = Object.fromEntries((infra.containers ?? []).map((c) => [c.vmid, c]))
  const rows = guests
    .map((g) => ({ ...g, t: tel[g.vmid] }))
    .map((g) => ({
      ...g,
      bad:
        (g.t?.root_ro ? 3 : 0) + ((g.t?.root_used_pct ?? 0) >= 80 ? 1 : 0) + (g.mem_pct >= 95 ? 1 : 0) + (g.t?.oom_kills ? 1 : 0) +
        ((g.t?.thin_pct ?? 0) - (g.t?.root_used_pct ?? 0) >= 25 ? 1 : 0),
    }))
    .sort((a, b) => b.bad - a.bad || Number(a.vmid) - Number(b.vmid))
  return (
    <Panel title="Containers and VMs" kicker={`${guests.filter((g) => g.status === 'running').length} running of ${guests.length}`} pad={false}>
      <div className="max-h-[480px] overflow-auto">
        <table className="w-full text-sm">
          <thead className="sticky top-0 bg-panel">
            <tr className="border-b border-line text-left">
              {['ID', 'Name', 'Node', 'Status', 'CPU', 'Memory', 'Root used', 'Thin volume', 'OOM'].map((h) => (
                <th key={h} className="label whitespace-nowrap px-3 py-2 font-normal">{h}</th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((g) => (
              <tr key={g.vmid} className="border-b border-line/60 last:border-0">
                <td className="px-3 py-1.5 font-mono tnum text-ink-2">{g.vmid}</td>
                <td className="px-3 py-1.5 text-ink">{g.name}</td>
                <td className="px-3 py-1.5 font-mono text-xs text-ink-3">{g.node}</td>
                <td className={`px-3 py-1.5 font-mono text-xs ${g.t?.root_ro ? 'text-bad' : g.status === 'running' ? 'text-ink-2' : 'text-ink-3'}`}>
                  {g.t?.root_ro ? 'read-only' : g.status}
                </td>
                <td className="px-3 py-1.5 font-mono tnum">{g.status === 'running' ? `${g.cpu_pct.toFixed(0)}% · ${g.cores}c` : '—'}</td>
                <td className={`px-3 py-1.5 font-mono tnum ${tone(g.mem_pct, 95, 101)}`}>
                  {g.status === 'running' ? `${g.mem_pct.toFixed(0)}% of ${g.mem_gb} GB` : '—'}
                </td>
                <td className={`px-3 py-1.5 font-mono tnum ${tone(g.t?.root_used_pct, 80, 90)}`}>
                  {g.t?.root_used_pct != null ? `${g.t.root_used_pct.toFixed(0)}%` : '—'}
                </td>
                <td
                  className={`px-3 py-1.5 font-mono tnum ${
                    (g.t?.thin_pct ?? 0) - (g.t?.root_used_pct ?? 0) >= 25 ? 'text-warn' : 'text-ink-2'
                  }`}
                  title="Share of its thin volume actually allocated; far above Root used means it needs a trim"
                >
                  {g.t?.thin_pct != null ? `${g.t.thin_pct.toFixed(0)}%` : '—'}
                </td>
                <td className={`px-3 py-1.5 font-mono tnum ${g.t?.oom_kills ? 'text-warn' : 'text-ink-3'}`}>{g.t?.oom_kills || '—'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Panel>
  )
}

/** Storage, containers, app hosts, backups and alerts. Renders nothing until the collector publishes `infra`. */
export function Infra() {
  const infra = health.infra
  if (!infra) return null
  return (
    <div className="mt-5 space-y-3">
      <Alerts infra={infra} />
      <div className="grid gap-3 lg:grid-cols-2">
        <Backups infra={infra} />
        <AppHosts infra={infra} />
      </div>
      <Storage infra={infra} />
      <Nodes infra={infra} />
      <Containers infra={infra} />
    </div>
  )
}
