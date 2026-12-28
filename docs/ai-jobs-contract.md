# AI jobs contract

**Version 2 · 2026-12-28.** This is the one way a Future Gadget Labs app may use Claude on a subscription. It
exists so AI work scales across the worker pool and every token can be traced to a project and a purpose.

## The rule

Apps never call `claude -p`, the Anthropic SDK or an API key themselves to spend subscription tokens. Each
app **queues a job** and the **worker pool** runs it. The pool is dedicated containers, each logged into one
Claude subscription.

```
app server ──queue──▶ its job queue ◀──claim (poll)── worker container ──claude -p──▶ subscription
     ▲                                                     │                  (or an open-weight model)
     └──────────── result + meta (model, tokens, $, time) ─┘
                                                           └─▶ job ledger (one JSON line per job) ─▶ Watchtower
```

Interactive coding sessions, a person working in Claude Code, are not jobs and aren't covered here.
Watchtower measures those from session transcripts.

## 1. The queue each app serves

These four endpoints are the same protocol PolyEdge, fg-collect, fg-crypto, polyarbs, PolyWeather and
PolyCompute already serve. polyresearch's `site/worker_api.py` and fg-collect-core's `internal/agentjobs` are
working examples.

| Endpoint | Body | Answer |
|---|---|---|
| `POST /api/v1/worker/claim` | `{worker, info}` | `{"job": {...}}` or `{"job": null}` |
| `POST /api/v1/worker/jobs/{id}/result` | `{worker, model, output, meta}` | 2xx |
| `POST /api/v1/worker/jobs/{id}/fail` | `{worker, error}` | 2xx |
| `POST /api/v1/worker/jobs/{id}/release` | `{worker, reason}` | 2xx. A usage limit was hit: put the job back on the queue. |

Access rules:
- **Token:** a bearer token used for nothing else (`<APP>_WORKER_TOKEN`).
- **Who may call:** only the worker hosts on the LAN, by address allowlist, and never through the Cloudflare tunnel.
- **Lost workers:** a job claimed but not finished within its timeout goes back on the queue.

## 2. What every job carries

| Field | Required | Meaning |
|---|---|---|
| `id` | yes | The app's job id (string or int) |
| `kind` | yes | Same as `purpose`, kept for older workers |
| `prompt`, `schema` | yes | The full prompt and the JSON Schema the output must match |
| `model` | yes | `haiku`, `sonnet`, `opus`, a full model id, or `open-weight` |
| `effort` | no | `low` (default), `medium` or `high` |
| `timeout_s`, `tools` | no | Defaults are 900 s and no tools. Tools only if the job needs them (e.g. `WebSearch,WebFetch`). |
| `images` | no | `[{"name": "front.jpg", "url": "http://<app LAN host>/..."}]`: images the model must look at. The worker downloads each one (sending the app's worker token as `Authorization: Bearer`), saves it as `name` in a fresh folder for the job, runs Claude with that folder as its working directory and `Read` allowed, and tells the model the local file names. The folder is deleted afterwards. Image URLs must be on the app's own LAN host. |
| **`project`** | **yes** | GitHub `Org/repo` the work is for, e.g. `FG-PolyLabs/polyedge` |
| **`category`** | **yes** | `workflow`, `maintenance` or `development` (see below) |
| **`purpose`** | **yes** | A stable snake_case slug for this kind of job, ≤ 40 chars, e.g. `market_recheck`, `price_review`, `receipt_extract`. This is the unit Watchtower breaks usage down by, so don't put ids or dates in it. |
| `purpose_note` | no | ≤ 80 chars of plain description. Never user data, names, prices or prompt text. |
| `trigger` | no | `schedule`, `event`, `user` or `manual` |

### Categories: is this running, maintaining or building the app?

- **`workflow` (running):** the product doing its job. Analyses, pricing, triage, extraction, summaries,
  answers to the owner's questions, scheduled reports the product produces.
- **`maintenance` (maintaining):** keeping it healthy. Data repair and backfills, log or incident triage,
  monitoring checks, QA or evaluation of the app's own outputs, dependency and infra upkeep, reports about the
  system itself.
- **`development` (building):** automated engineering on the codebase. Code review, test or doc generation,
  migrations written by AI. A person coding in Claude Code is also development, but it's measured from
  transcripts, not jobs.

If you're unsure, use the category the job's *outcome* serves: users, uptime, or the code.

## 3. Rules for apps

1. **Cheapest model that's good enough.** Use `haiku`/`low` for triage, classification and extraction,
   `sonnet` for analysis, and `opus` only where cheaper models measurably fall short (say why in a code
   comment). Use `open-weight` only for jobs that fit [section 4](#4-the-free-ai-type-open-weight). It is
   never allowed for the jobs listed there under "Never use it for".
2. **Budgets.** Set a daily cap per purpose, deduplicate (an idempotency key per item), and never retry in a
   loop. On `fail`, the app decides the fallback (for `open-weight`
   jobs, within the limits in section 4: never a silent switch to Claude). On `release`, back off; don't requeue straight away.
3. **Keep the meta.** Store the returned `meta` (model, tokens, `cost_usd`, `duration_s`, account) against
   the job, plus the job's **outcome** where the app can tell (used, accepted, discarded, led to a sale or
   trade). That join is how value per token gets measured later.
4. **No user data in metadata.** `project`, `category`, `purpose`, `purpose_note` and `trigger` reach
   Watchtower, which publishes totals on a public site.
5. **Document it everywhere the architecture is described.** Keep every infrastructure and architecture
   document accurate about how the project uses the worker pool:
   - `ARCHITECTURE.md` (or equivalent) gets an **"AI jobs"** section listing each purpose with its category,
     model, trigger, expected daily volume and daily cap. It also explains how the app queues jobs and uses
     the results, what happens on `fail` and `release`, and that the app holds no LLM key.
   - Diagrams, READMEs, deploy docs and runbooks show AI work flowing **app queue → worker pool
     (claude-workernode-1/2/3) → result back to the app**. Remove anything that says the app calls Claude
     directly or that agent1/agent2 run its workers.
   - Infra and deploy docs record the worker token's env var name and where the worker allowlist is set (the
     file or env that deploys keep), so a redeploy can't silently drop it. Never record the token value.
   - Infra repos (Terraform, compose, host setup) describe the worker containers they depend on or provision,
     and repos that own worker code document the ledger, account labels and claiming rules.

## 4. The free AI type (`open-weight`)

`open-weight` jobs run on free hosted open-weight models, or on the owner's own GPU machine. They go through
the same queue, protocol and ledger as every other job.

### What it guarantees

- **Never Claude, never money.** An `open-weight` job never runs on Claude, never uses any Claude
  subscription allowance and never costs money.
- **Format only.** The pool checks that the output matches the job's `schema`. It does not check that the
  answer is true.
- **No speed or uptime promise.** Free models can be slow, rate-limited or unavailable for hours.

### When it fails

If an `open-weight` job fails, times out or is released, the app **must not quietly send the same job to
Claude**. It does one of these instead:
- shows "couldn't do this now" where the result would have appeared;
- tries again later, within the job's daily cap and never in a loop (rule 3.2);
- shows a button the owner can press to retry it, or to run it on Claude on purpose.

### Pick it when all three hold

- The input and output are **short text**.
- There is a **clear right answer**.
- A mistake is something the owner can **easily spot and undo**.

Examples: tidy a title, tag a note, summarize a public page.

### Never use it for

- anything that sets a price, places a trade or spends money;
- anything that changes or deletes a record without the owner's click;
- private code, customer details, finances or photos, whatever the job does with them.

### The app checks the answer

Because the pool checks format only, the app checks everything it can before it uses a result. For example:
- the value is one from an allowed list;
- a number is within the expected range;
- a quoted name actually exists in the app's data.

If a check fails, treat it like a failed job (above).

### Nothing waits on it

No user action, page load, schedule or other job may block on an `open-weight` result. Queue the job, carry
on, and use the result when it arrives.

### Asking for it in a feature request

To ask for a feature's AI work to use the free type, put this line in the request:

> Use the free AI type; don't use Claude for this.

### Which type to use

| Job | Type to use | Why |
|---|---|---|
| Tidy a title | `open-weight` | Short text, clear right answer, easy to spot and undo |
| Tag a note | `open-weight` | The tag comes from an allowed list the app checks |
| Summarize a public page | `open-weight` | Public input, read by a person, nothing acts on it |
| Set or suggest a price | Claude (or no AI) | Touches money |
| Place a trade | Claude (or no AI) | Spends money |
| Change or delete a record without a click | No AI | Records change only on the owner's click |
| Anything involving photos | Claude | Photos are never sent to `open-weight` |

## 5. Getting a new app onto the pool

Send the worker-pool owner (the Watchtower session) a registration with:
- app name
- LAN base URL
- the token's env var name
- `project`
- the purposes it will send, with expected daily volume

The owner then:
1. adds the app to `WORKER_SOURCES` on every worker container, with `"project"` as the default for jobs that
   leave it out
2. stores the token on the workers
3. confirms once jobs flow

The app's side is to allowlist the worker hosts' addresses, which the owner provides privately.

## 6. The job ledger (worker side)

After every job attempt, the worker appends one line to
`~/.local/state/fgl-ai-jobs/YYYY-MM-DD.jsonl` (UTC day) on its container. Watchtower's collector reads these
over SSH and publishes per-day totals only.

```json
{"v": 1, "ts": "2026-12-07T16:14:43Z", "started": "2026-12-07T16:14:02Z",
 "worker": "claude-workernode-3/2", "account": "C", "rank": 1,
 "source": "polyedge", "job_id": "163",
 "project": "FG-PolyLabs/polyedge", "category": "workflow", "purpose": "market_recheck", "trigger": "schedule",
 "model_requested": "sonnet", "model": "claude-sonnet-5-5", "effort": "low", "provider": "claude",
 "tokens": {"input": 2210, "output": 612, "cache_read": 96120, "cache_write": 18240},
 "cost_usd": 0.031, "duration_s": 41.2, "turns": 2, "status": "ok",
 "meter": {"five_hour": 0.42, "seven_day": 0.88, "five_hour_resets": "...", "seven_day_resets": "..."}}
```

- **`account`:** the label from `WORKER_ACCOUNT_LABEL` (`A`, `B`, `C`…). Never an email.
- **`status`:** `ok`, `error`, `released` (usage limit) or `timeout`.
- **`provider`:** `claude`, or `open-weight:<provider>` (tokens may be 0 there).
- **`tokens`:** summed over every model the session used (`modelUsage` in `claude -p` output). `cost_usd` is
  the CLI's API-equivalent figure; on a subscription the marginal cost is $0.
- **`meter`:** the account's own share of its 5-hour and 7-day limits, from the stream's `rate_limit_event`.
  It counts all use of that account, not only this job.
- **Missing fields:** if a job arrives without `project`/`category`/`purpose`, the worker records the
  source's default `project`, `workflow` and `kind`, so older apps still count.
- **Never in the ledger:** no prompt text, no output, no user data.
- **Images:** the ledger records `images: <count>`, never names or URLs.

### Worker behaviour that goes with it

- **Image jobs:**
  - Download every image before starting Claude: at most 10 per job and 15 MB each. Only accept URLs on the
    claiming source's host.
  - Add a line listing the local file names to the prompt, and run with tools `Read`, or the job's own
    `tools` plus `Read`.
  - If a download fails, report `fail` with the reason; don't run the job half-blind.

- **Headroom-aware claiming:** after each job the worker knows its account's meter. Above 85% of the 5-hour
  window it stops claiming until the window resets. Between 50% and 85% it waits in proportion before
  claiming, so accounts with more room take more work. `rank` still applies: rank 1 claims first.
- **Job-type affinity (optional):** prefer purposes the container has run recently, to keep its prompt
  cache warm. Headroom always overrides affinity.
