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
