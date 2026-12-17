// Schemas for the files in /data. The collector writes these; the site only reads them at build time.
// Bump schema_version in both places when a shape changes.

export type ServiceStatus = 'ONLINE' | 'DEGRADED' | 'OFFLINE'
export type DisplayStatus = ServiceStatus | 'STALE'

export interface Org {
  id: string
  name: string
  color: string
  description?: string
}

export interface CollectorMeta {
  host: string
  version: string
  run_id: string
  duration_ms: number
  mock?: boolean
}

interface Envelope {
  schema_version: number
  generated_at: string
  collector: CollectorMeta
}

export interface Service {
  id: string
  name: string
  org: string
  project?: string | null
  kind: 'node' | 'lxc' | 'vm' | 'pages' | 'worker' | 'network' | 'external'
  host: string
  public_url?: string | null
  check: 'http' | 'tcp' | 'ping' | 'heartbeat'
  status: ServiceStatus
  latency_ms: number | null
  uptime_streak_hours: number
  uptime_30d_pct: number
  last_checked: string
  last_change: string
  /** Oldest first, one entry per collector run. */
  history: ServiceStatus[]
  notes?: string | null
}

export interface PveNode {
  id: string
  name: string
  role: string
  cpu: string
  cpu_pct: number
  mem_used_gb: number
  mem_total_gb: number
  disk_used_tb: number
  disk_total_tb: number
  uptime_days: number
  guests_running: number
  guests_total: number
  pve_version: string
}

export interface HealthData extends Envelope {
  orgs: Org[]
  nodes: PveNode[]
  services: Service[]
  /** storage, guests, app hosts, backups and alerts (absent in older data) */
  infra?: InfraHealth
}

export interface InfraAlert {
  id: string
  level: 'critical' | 'warn'
  title: string
  detail: string
}

export interface InfraHealth {
  api?: boolean
  error?: string
  alerts: InfraAlert[]
  nodes?: { node: string; status: string; cpu_pct: number; maxcpu: number; mem_pct: number; mem_total_gb: number; root_pct: number;
    uptime_days: number; guest_mem_alloc_pct: number; guest_cores_alloc: number }[]
  storage?: { node: string; storage: string; type: string; status: string; shared: boolean; used_pct: number | null; total_gb: number }[]
  thin_pools?: { node: string; pool: string; size_gb: number; data_pct: number | null; meta_pct: number | null; overcommit: number | null }[]
  telemetry?: { node: string; age_minutes: number; last_fstrim: number | null; volume_groups: { vg: string; free_gb: number; size_gb: number }[] }[]
  containers?: { node: string; vmid: string; name: string; status: string; root_ro?: boolean; root_used_pct?: number | null;
    thin_pct?: number | null; oom_kills: number }[]
  guests?: { vmid: string; name: string; kind: string; node: string; status: string; uptime: number; cpu_pct: number; cores: number;
    mem_pct: number; mem_gb: number }[]
  docker_hosts?: { vmid: string; name: string; containers: number; problems: { name: string; status: string }[];
    images_reclaimable: string; dangling_images: number; dangling_volumes: number;
    postgres: { name: string; running: boolean; ready?: boolean | null; core_files?: number; wal_bytes?: number | null; db_bytes?: number | null }[] }[]
  backups?: { id: string; name: string; ok: boolean | null; at: string | null; age_hours: number | null; max_age_hours: number;
    error: string | null; files: { name: string; bytes: number }[]; problem: string | null }[]
}

/** One project's activity on one local day (velocity.json schema_version 2). */
export interface DayMetrics {
  commits: number
  additions: number
  deletions: number
  /** commits with a Co-Authored-By: Claude trailer */
  claude: number
  /** "your hours": this project's share of session time that day */
  hours: number
  prs: number
  /** source + tests + config lines (added + deleted); lockfiles, generated, data and binaries left out */
  code: number
  /** test-file lines (added + deleted), part of code */
  tests: number
  docs: number
  /** non-trivial code lines written this day, and how many of them were deleted again within the rework window */
  written: number
  reworked: number
  /** change sets (one repo's commits within one working session) that started this day */
  sets: number
  /** commits whose per-file stats haven't been fetched yet */
  unclassified: number
  /** senior-engineer-equivalent hours from the judge: median and 80% range, summed over judged change sets */
  senior: number
  senior_low: number
  senior_high: number
  /** change sets judged (compare with sets for coverage) */
  judged: number
}

export interface Sprint {
  name: string
  start: string
  end: string
  goal: string
  points_committed: number
  points_done: number
  status: 'active' | 'closed'
}

export interface VelocityData extends Envelope {
  method: {
    timezone: string
    your_hours: string
    lines: string
    code_lines: string
    change_sets: string
    senior_hours: string
    rework: string
    rework_window_days: number
    sources: string
  }
  judge: {
    prompt_version: string
    models: string[]
    judged_sets: number
    total_sets: number
    first_judged_date: string | null
    /** how the judge was checked against the owner's own estimates */
    calibration: { date: string; pairs: number; inside_range: number; judge_over_you: number | null; blind: boolean } | null
  } | null
  /** share of counted commits with per-file stats (code lines are complete at 1) */
  file_coverage: number
  excluded: { merge_commits: number; bot_commits: number; automated_commits: number; repos: string[] }
  orgs: Org[]
  /** id is "Org/repo": repo names repeat across orgs */
  projects: { id: string; org: string; name: string; private: boolean; archived: boolean }[]
  /** active days only, in method.timezone, ascending */
  days: { date: string; by_project: Record<string, DayMetrics> }[]
  sprints: Sprint[]
}

export interface AgentProjectDay {
  sessions: number
  prompts: number
  responses: number
  /** per-session attention; summed across sessions, so it overlaps. Use AgentsData.days[].attention_h for your time. */
  attention_h: number
  busy_h: number
  tokens_in: number
  cache_read: number
  tokens_out: number
}

export interface AgentsData extends Envelope {
  method: { timezone: string; sources: string; attention: string; busy: string; parallel: string; automated: string }
  hosts: { name: string; scanned_at: string | null; files: number }[]
  days: {
    date: string
    /** your attention that day, counted once across sessions and hosts */
    attention_h: number
    interactive: Record<string, AgentProjectDay>
    automated: Record<string, AgentProjectDay>
    parallel: { any_busy_h: number; agent_busy_h: number; peak: number }
    models: Record<string, number>
  }[]
}

export interface SubscriptionRow {
  account: string
  project: string
  category: 'development' | 'workflow' | 'maintenance'
  /** rnd = building and maintaining; runtime = the apps doing their job (operating cost, never in productivity ratios) */
  cost_center?: 'rnd' | 'runtime'
  source: string
  purpose: string
  tokens_in: number
  tokens_out: number
  cache_read: number
  cache_write: number
  jobs: number
  sessions: number
  cost_usd: number
}

export interface SubscriptionsData extends Envelope {
  method: { timezone: string; meter: string; tokens: string; categories: string; cost_centers?: string; cache_hit?: string }
  accounts: { label: string; role: string; probe_host: string }[]
  /** usage meter samples, 0-1 shares of each window */
  meter: {
    t: string
    account: string
    five_hour: number | null
    seven_day: number | null
    status?: string | null
    five_hour_resets?: number | null
    seven_day_resets?: number | null
  }[]
  days: { date: string; rows: SubscriptionRow[] }[]
  /** the Suggestions tab: worker-job efficiency over the last N days (absent before collector support) */
  efficiency?: EfficiencyReport
}

export interface EfficiencyPurpose {
  source: string
  purpose: string
  project: string
  jobs: number
  per_day: number
  peak_day: number
  prev_jobs: number
  expected_per_day: number | null
  ok: number
  released: number
  paused?: number
  failed: number
  hashed?: number
  duplicates?: number
  model: string
  effort: string
  open_weight_share: number
  avg_turns: number
  avg_images: number
  avg_input: number
  avg_output: number
  avg_cache_read: number
  avg_cache_write: number
  avg_duration_s: number
  load: number
  load_share: number
  output_share: number
}

export interface EfficiencySuggestion {
  rule: string
  severity: 'high' | 'medium' | 'low'
  source: string | null
  purpose: string | null
  project: string | null
  title: string
  detail: string
  action: string
  /** estimated share of the window's weighted load this would save; null when it can't be estimated */
  saving_share: number | null
}

export interface EfficiencyReport {
  window_days: number
  from: string
  to: string
  totals: { jobs: number; load: number; output: number; open_weight_share: number }
  method: string
  purposes: EfficiencyPurpose[]
  suggestions: EfficiencySuggestion[]
}

export type ChangeType = 'feature' | 'fix' | 'perf' | 'infra' | 'security' | 'docs' | 'breaking'

export interface ChangelogData extends Envelope {
  orgs: Org[]
  entries: {
    id: string
    date: string
    project: string
    org: string
    repo: string
    version: string
    type: ChangeType
    title: string
    body?: string | null
    url?: string | null
  }[]
}

export type RoadmapStatus = 'in_progress' | 'planned' | 'shipped'

export interface RoadmapData extends Envelope {
  orgs: Org[]
  milestones: { id: string; title: string; target: string }[]
  items: {
    id: string
    title: string
    project: string
    org: string
    status: RoadmapStatus
    milestone: string
    priority: 'P0' | 'P1' | 'P2' | 'P3'
    target: string
    progress: number
    tags: string[]
    url?: string | null
  }[]
}

export interface AiUsageData extends Envelope {
  period: { from: string; to: string }
  production: {
    note?: string
    totals: {
      api_calls: number
      tokens_in: number
      tokens_out: number
      pipeline_runs: number
      failed_runs: number
      est_cost_usd: number
    }
    by_model: { model: string; provider: string; api_calls: number; tokens_in: number; tokens_out: number }[]
    by_app: { project: string; api_calls: number; tokens: number; pipeline_runs: number; top_jobs: string[] }[]
    daily: { date: string; api_calls: number; tokens_in: number; tokens_out: number; pipeline_runs: number }[]
  }
  engineering: {
    note?: string
    totals: {
      sessions: number
      hours: number
      prs_opened_with_ai: number
      prs_reviewed_by_ai: number
      commits_co_authored: number
    }
    by_agent: { agent: string; kind: 'cloud' | 'local'; sessions: number; hours: number; tokens: number }[]
    by_project: { project: string; share: number }[]
    weekly: { week_start: string; sessions: number; by_category: Record<string, number> }[]
    highlights: string[]
  }
}

// ---- factory.json: each suite's software-factory ledger (collector module `factory`) ----

export interface FactoryTokens {
  input: number
  output: number
  cache_write: number
  cache_read: number
}
export interface FactorySpend {
  runs: number
  errors: number
  tokens: FactoryTokens
  /** API-equivalent dollars: a yardstick, not a bill */
  api_usd: number
  model_minutes: number
}
export interface FactoryRequest {
  issue_repo: string
  issue: number
  app: string
  kind: string | null
  status: string
  /** title, url, prs and rework_of exist only when the suite's titles is true */
  title?: string
  url?: string
  prs?: string[]
  rework_of?: string
  created_at: string | null
  approved_at: string | null
  first_pr_at: string | null
  merged_at: string | null
  estimate_hours_upfront: number | null
  estimate_hours_final: number | null
  delivered_hours: number
  estimate_source: string | null
  spend: FactorySpend
  by_phase: Record<string, FactorySpend>
  by_role: Record<string, FactorySpend>
  fix_rounds: number
  revisions: number
  first_pass: boolean
  owner_touches: number | null
  retries: number
  lead_hours: number | null
  approval_wait_hours: number | null
  review_wait_hours: number | null
}
export interface FactoryMonth {
  month: string
  merged: number
  delivered_hours: number
  spend: FactorySpend
  rework_api_usd: number
  rework_share: number
  api_usd_per_delivered_hour: number | null
  first_pass_rate: number | null
  median_lead_hours: number | null
  owner_touches: number | null
}
/** One UTC day's usage for one app and role */
export interface FactoryDay extends FactorySpend {
  date: string
  app: string
  role: string
}
export interface FactorySuite {
  suite: string
  status: 'ok' | 'missing'
  titles: boolean
  error: string | null
  /** the ledger's own generated_at; null when missing */
  generated_at: string | null
  engine: string | null
  months: FactoryMonth[]
  days: FactoryDay[]
  requests: FactoryRequest[]
}
export interface FactoryData extends Envelope {
  method: Record<string, string>
  suites: FactorySuite[]
}
