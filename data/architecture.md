# Homelab architecture

Everything public reaches the homelab through one Cloudflare tunnel; nothing listens on the home router. App
servers run in LXC containers on a five-node Proxmox cluster, mostly with Docker Compose. Static frontends live on
GitHub Pages or Cloudflare Pages, so they keep working when the homelab is off. AI work goes through a dedicated
worker pool. Each worker container is logged into one Claude subscription, and every job leaves a ledger line that
Watchtower turns into usage numbers.

> Hostnames and CT numbers are verified (Dec 2026). Hardware specs aren't collected yet, so they're left out.
> Private addresses are never published here.

## Topology

```mermaid
flowchart LR
  user([Visitor]) --> cf[Cloudflare edge<br/>DNS + Access]
  user --> pages[GitHub Pages<br/>Watchtower]
  cf -->|tunnel| apps

  subgraph apps[App containers, proxmox1-3]
    c114[CT 114<br/>fg-collect]
    c117[CT 117<br/>COGS subledger]
    c118[CT 118<br/>PolyEdge]
    c124[CT 124<br/>CryptoLabs]
    c126[CT 126<br/>PolyArbs]
    c127[CT 127<br/>PolyWeather]
    c131[CT 131<br/>polycommon-data<br/>PolyCompute + data apps]
    c119[CT 119<br/>polyllm<br/>open-weight models]
  end

  subgraph work[Nodes 4 and 5]
    a1[agent1<br/>coding + Watchtower collector]
    a2[agent2<br/>coding]
    a3[CT 128 agent3-chile<br/>regional PolyEdge worker]
    w1[CT 135<br/>claude-workernode-1]
    w2[CT 136<br/>claude-workernode-2]
    w3[CT 137<br/>claude-workernode-3]
  end

  w1 & w2 & w3 -->|claim jobs| apps
  a3 -->|claim jobs| c118
  a1 -->|collector, ssh| w1 & w2 & w3
  a1 -->|push data/| pages
```

## AI agent orchestration

Agents work here in three separate ways. **Factories** build software, one per project. The **worker pool** runs small
AI jobs for the live apps. **Interactive sessions** handle admin, reviews and anything that doesn't fit the other two.
Phil and GitHub connect them: agents in different lanes never talk to each other.

```mermaid
flowchart TB
  phil([Phil])

  subgraph build[Software factories: one container and one queue each]
    f1[Collectibles]
    f2[Investments]
    f3[Polylabs]
    f4[CryptoLabs]
    f5[HomeLabs]
    f6[GameJam]
  end

  subgraph hands[Interactive sessions]
    adm[Claude Code on the coding hosts<br/>admin, reviews, migrations]
    sub[Subagents, when asked for]
    adm -.-> sub
  end

  subgraph ask[Data desks]
    dd[Collectibles · Investments · Polylabs<br/>read-only answers]
  end

  subgraph run[Worker pool: 3 containers, 9 slots]
    wp[Short jobs: card checks,<br/>market analyses, reviews]
  end

  phil -->|request in Slack| build
  phil -->|prompt| adm
  phil -->|question in Slack| dd
  build -->|pull requests| gh[(GitHub)]
  adm -->|pull requests| gh
  phil -->|merges| gh
  gh -->|deploy| live[Live apps]
  live -->|queue jobs| wp
  wp -->|results| live
```

### Inside a factory

A coordinator program, not an AI, runs each request through fixed steps. It starts one role at a time and holds the
state. The roles hand work over through files in the request's branch (`requirements.md`, `spec.md`, the tests), not
by chatting. Phil decides twice: he approves the requirements and he merges.

```mermaid
flowchart LR
  req([Request]) --> ba[Business analyst<br/>requirements]
  ba --> g1{Phil<br/>approves}
  g1 --> spec[Engineer<br/>spec]
  spec --> tests[Tester<br/>acceptance tests]
  tests --> code[Engineer<br/>builds]
  code --> checks[Repo checks and<br/>acceptance tests]
  checks --> chk[Business analyst<br/>checks the result]
  checks -->|failed| code
  chk -->|gaps, up to the<br/>fix-round limit| code
  chk --> pr[Pull request]
  pr --> g2{Phil<br/>merges}
```

### Are we swarming?

**No. We're at level 3 of 5: parallel pipelines.** Many agents run at once, but each works on its own task. In a
swarm, many agents would split one problem, share what they find and reassign work among themselves.

| Level | What it means | Here |
|---|---|---|
| 0 · One session | One person, one conversation | Where this started |
| 1 · Session with helpers | A session sends subagents to look things up or do side tasks | Used in interactive sessions, when asked for |
| 2 · Pipeline | Specialist roles pass one task along in fixed steps | Every factory |
| **3 · Parallel pipelines and pools** | **Many independent pipelines and workers run side by side** | **We are here: 6 factories and a 9-slot pool** |
| 4 · Coordinated team | A lead agent splits one goal into parts, runs them in parallel and merges the results | Partly: requests can be split and ordered, but each factory still builds one part at a time |
| 5 · Swarm | Many agents share live state and reorganize themselves with little supervision | Not built |

Measured over the 14 days to 26 December 2026:

| Lane | Most at once | Average while busy | Agent hours |
|---|---|---|---|
| Six factories (1,226 role runs) | 5 | 1.3 | 54 |
| Worker pool (8,331 jobs) | 9 | 2.2 | 38 |
| Interactive sessions and subagents | 9 | 2.2 | 72 |

"Most at once" is counted within each lane. A single factory never runs more than one role at a time.

### What would move us up

The next step is level 4, not a swarm. In order of value:

1. **Build independent requests in parallel** inside a busy factory. Each request already has its own working copy.
2. **Review in parallel**: separate security, design and architecture reviewers on the finished diff.
3. **A lead agent** that settles routine decisions and brings Phil only the ones that need him.

Two limits come first. Subscription usage already pauses factories, and every merge waits for one person. More
agents would mostly make both queues longer.

## AI worker nodes

AI work is **pulled, not pushed**. Each app keeps its own job queue. Worker containers poll every queue and take a
job when they have a free slot. Nothing sits in front of them, so adding a container adds capacity without touching
any app. The full rules are in [the AI jobs contract](https://github.com/FutureGadgetLabs-Watchtower/futuregadgetlabs-watchtower.github.io/blob/main/docs/ai-jobs-contract.md).

```mermaid
flowchart LR
  subgraph appsq[Apps: each serves /api/v1/worker/*]
    pe[PolyEdge]
    fc[fg-collect]
    fcr[fg-crypto]
    pa[PolyArbs]
    pw[PolyWeather]
    pc[PolyCompute]
    mt[Market tracker]
  end

  subgraph pool[Worker pool: one Claude subscription per container]
    w3[CT 137 · account C<br/>rank 1, primary]
    w1[CT 135 · account B<br/>rank 2, overflow]
    w2[CT 136 · account A<br/>rank 2, overflow]
  end

  appsq -->|job: prompt, schema, model,<br/>project, category, purpose| pool
  pool -->|claude -p| subs[(Claude subscriptions<br/>A · B · C)]
  pool -->|model: open-weight| ow[(OpenRouter / Ollama on CT 119)]
  pool -->|result + meta:<br/>model, tokens, $, time, meter| appsq
  pool -->|one JSON line per job| ledger[(job ledger<br/>on each container)]
  ledger -->|ssh, every 15 min| wt[Watchtower collector<br/>on agent1]
```

| | |
|---|---|
| **Containers** | CT 135, 136, 137, all Ubuntu 24.04, 2 CPU, 4 GB, 20 GB, spread over nodes 4 and 5. Each runs `polyedge-worker` (PolyEdge plus every app in `WORKER_SOURCES`) and `fgl-agent-worker` (market tracker) as user services. |
| **One subscription each** | A container's Claude login is its subscription. Account C is the primary for app work; A and B are overflow because they're also used for coding. |
| **Routing** | `rank`: rank 1 claims first, and rank 2 only gets work when rank 1 has no free slot or is paused at a limit. Next is headroom-aware claiming: each worker reads its account's usage meter after every job, backs off as it fills, and stops above 85% of the 5-hour window. |
| **Limits** | When an account hits a limit, the worker hands the job back (`release`), every slot on that account waits for the reset, and another container takes the work. |
| **Models** | `haiku` for triage and extraction, `sonnet` for analysis, `opus` only where needed. Jobs routed to `open-weight` run on OpenRouter or the Ollama models on CT 119 at no subscription cost. |
| **Access** | Each app has its own worker token and accepts worker calls only from the worker hosts' LAN addresses, never through the tunnel. |
| **What a job declares** | `project` (GitHub `Org/repo`), `category` (`workflow` = running the app, `maintenance` = keeping it healthy, `development` = building it) and `purpose` (a stable slug such as `market_recheck`). |
| **Scaling** | A new container is a login plus the same two services and settings. A new app registers its queue in `WORKER_SOURCES` and allowlists the worker hosts. |

## Watchtower data flow

```mermaid
sequenceDiagram
  participant T as cron on agent1
  participant C as collector (sync_watchtower.py)
  participant G as GitHub (via the Watchtower GitHub App)
  participant H as Coding hosts + worker containers
  participant J as Judge (judge.py)
  participant R as Watchtower repo
  participant P as GitHub Pages

  T->>C: every 15 min, via collector/run.sh
  C->>G: new commits, per-file stats, merged PRs
  C->>H: ssh: agents_scan.py (session transcripts), job ledgers, usage meters
  T->>J: hourly: estimate engineering hours per change set
  C->>C: privacy check: no emails, private IPs or keys
  C->>R: commit data/*.json, push with a deploy key
  R->>P: deploy.yml validates and builds the static site
  Note over P: If the homelab is off, the site keeps serving the last push.
```

Only per-day totals are published. Commit messages, diffs, prompts, outputs and account emails stay on the
hosts.

## Project stacks

| Project | Org | Runs on | AI work |
|---|---|---|---|
| fg-collect-core / fg-collect-admin | FG-CollectShop | CT 114, Cloudflare Pages | price, shop and receipt reviews via the worker pool |
| polyedge | FG-PolyLabs | CT 118 | market analyses, re-checks, scan triage, chat |
| polyarbs | FG-PolyLabs | CT 126 | worker jobs |
| polyweather | FG-PolyLabs | CT 127 | research plans and analyses |
| polycompute + esports, crypto and equities data apps | FG-PolyLabs | CT 131 | PolyCompute via the worker pool |
| fg-crypto-portfolio | FG-CryptoLabs | CT 124 | weekly playbooks, worker checks |
| market tracker | FG-CollectLabs | behind market.futuregadgetlabs.com | deal vetting, data triage |
| tcg-cogs-subledger | FGL-Services | CT 117 | none |
| fgl-watchtower | FutureGadgetLabs-Watchtower | GitHub Pages, collector on agent1 | engineering-hours judge |

## Conventions

- **AI goes through the worker pool.** No app server calls `claude -p` or holds an LLM key. Every job declares its
  project, category and purpose (see the contract).
- **Auth.** Public routes on the tunnel sit behind a Google sign-in allowlist.
- **Backlog.** GitHub issues labelled `backlog`, in private repos only.
