// Acceptance tests for scripts/validate-data.mjs and the shipped data/factory.json sample.
// Node's built-in runner, no dependencies:  node --test scripts/validate-data.test.mjs
// Requirement numbers (R11, R12, ...) refer to the change's requirements.md.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const script = path.join(root, 'scripts', 'validate-data.mjs')
const dataDir = path.join(root, 'data')
const TITLE_KEYS = ['title', 'url', 'prs', 'rework_of']

const run = (...args) => spawnSync(process.execPath, [script, ...args], { encoding: 'utf8' })
const sample = () => JSON.parse(fs.readFileSync(path.join(dataDir, 'factory.json'), 'utf8'))

/** Copy data/ to a temp dir, let `mutate` change factory.json, then validate that copy. */
function validateWith(mutate) {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'wt-validate-'))
  try {
    fs.cpSync(dataDir, tmp, { recursive: true })
    const f = path.join(tmp, 'factory.json')
    const d = JSON.parse(fs.readFileSync(f, 'utf8'))
    const out = mutate(d) ?? d
    fs.writeFileSync(f, typeof out === 'string' ? out : JSON.stringify(out, null, 2))
    return run(tmp)
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
  }
}
const okSuite = (d) => d.suites.find((s) => s.status === 'ok')
const privateSuite = (d) => d.suites.find((s) => s.titles === false)

function assertFails(r, re = /factory\.json/) {
  assert.equal(r.status, 1, `expected failure, got ${r.status}\n${r.stdout}${r.stderr}`)
  assert.match(r.stderr, re)
}

// --- Existing behaviour -------------------------------------------------------------------------

test('existing: npm run validate-data passes on the shipped data and lists factory.json (R11, R12)', () => {
  const r = run()
  assert.equal(r.status, 0, r.stderr)
  const line = r.stdout.split('\n').find((l) => l.startsWith('data ok'))
  assert.ok(line, r.stdout)
  for (const f of ['health.json', 'velocity.json', 'agents.json', 'subscriptions.json', 'factory.json']) {
    assert.ok(line.includes(f), `"data ok" line should list ${f}: ${line}`)
  }
})

test('existing: an explicit data dir argument validates that dir (copy of data/ passes)', () => {
  const r = validateWith(() => undefined)
  assert.equal(r.status, 0, r.stderr)
})

test('existing: private patterns are still refused in any data file', () => {
  const r = validateWith((d) => {
    d.suites[0].engine = 'built by someone@example.org'
  })
  assertFails(r, /factory\.json: contains an email address/)
})

// --- R11: factory.json checks --------------------------------------------------------------------

test('R11: a titles:false suite whose request has a title fails and names the file', () => {
  const r = validateWith((d) => {
    privateSuite(d).requests[0].title = 'leaked title'
  })
  assertFails(r, /factory\.json.*title/)
})

for (const key of ['url', 'prs', 'rework_of']) {
  test(`R11: a titles:false suite whose request carries "${key}" fails`, () => {
    const r = validateWith((d) => {
      privateSuite(d).requests[0][key] = key === 'prs' ? ['https://example.com/p/1'] : 'https://example.com/x'
    })
    assertFails(r, new RegExp(`factory\\.json.*${key}`))
  })
}

test('R11: missing envelope fails', () => {
  assertFails(validateWith((d) => {
    delete d.collector
  }))
})

test('R11: schema_version other than 1 fails', () => {
  assertFails(validateWith((d) => {
    d.schema_version = 2
  }))
})

test('R11: suites not an array fails', () => {
  assertFails(validateWith((d) => {
    d.suites = { a: 1 }
  }))
})

test('R11: a suite without a name fails', () => {
  assertFails(validateWith((d) => {
    delete d.suites[0].suite
  }))
})

test('R11: a bad status fails', () => {
  assertFails(validateWith((d) => {
    d.suites[0].status = 'stale'
  }))
})

test('R11: an ok suite without an ISO generated_at fails', () => {
  assertFails(validateWith((d) => {
    delete okSuite(d).generated_at
  }))
  assertFails(validateWith((d) => {
    okSuite(d).generated_at = 'yesterday-ish'
  }))
})

for (const k of ['months', 'days', 'requests']) {
  test(`R11: an ok suite whose ${k} is not an array fails`, () => {
    assertFails(validateWith((d) => {
      okSuite(d)[k] = null
    }))
  })
}

test('R11: a month not in YYYY-MM fails', () => {
  assertFails(validateWith((d) => {
    okSuite(d).months[0].month = 'Dec 2026'
  }))
})

test('R11: a day not in YYYY-MM-DD fails', () => {
  assertFails(validateWith((d) => {
    okSuite(d).days[0].date = '2026-12'
  }))
})

test('R11: a missing suite with null generated_at and empty arrays passes', () => {
  const r = validateWith((d) => {
    d.suites.push({ suite: 'gone', status: 'missing', titles: false, error: 'fetch timed out', generated_at: null,
      engine: null, months: [], days: [], requests: [] })
  })
  assert.equal(r.status, 0, r.stderr)
})

test('R11: no suites at all passes (collector with no factory_ledgers)', () => {
  const r = validateWith((d) => {
    d.suites = []
    d.method = {}
  })
  assert.equal(r.status, 0, r.stderr)
})

test('R11: a titles:true suite may carry titles and links', () => {
  const r = validateWith((d) => {
    const s = d.suites.find((x) => x.titles === true)
    s.requests[0].title = 'An invented title'
    s.requests[0].url = 'https://example.com/i/1'
  })
  assert.equal(r.status, 0, r.stderr)
})

test('R11: factory.json missing entirely fails', () => {
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'wt-validate-'))
  try {
    fs.cpSync(dataDir, tmp, { recursive: true })
    fs.rmSync(path.join(tmp, 'factory.json'))
    assertFails(run(tmp))
  } finally {
    fs.rmSync(tmp, { recursive: true, force: true })
  }
})

// --- R12: the shipped sample ---------------------------------------------------------------------

test('R12: sample is mock data with two suites, one titles:true and one titles:false', () => {
  const d = sample()
  assert.equal(d.schema_version, 1)
  assert.equal(d.collector.mock, true)
  assert.equal(d.suites.length, 2)
  assert.deepEqual(d.suites.map((s) => s.titles).sort(), [false, true])
  for (const s of d.suites) assert.equal(s.status, 'ok')
  assert.ok(Object.keys(d.method).length > 0, 'method definitions present')
})

test('R12: each sample suite has 3+ months, ~30 days over 2+ apps and 4+ roles, 10+ mixed requests', () => {
  for (const s of sample().suites) {
    assert.ok(s.months.length >= 3, `${s.suite}: months`)
    const dates = new Set(s.days.map((x) => x.date))
    assert.ok(dates.size >= 25, `${s.suite}: ~30 days of days rows, got ${dates.size}`)
    assert.ok(new Set(s.days.map((x) => x.app)).size >= 2, `${s.suite}: 2+ apps`)
    assert.ok(new Set(s.days.map((x) => x.role)).size >= 4, `${s.suite}: 4+ roles`)
    assert.ok(s.requests.length >= 10, `${s.suite}: 10+ requests`)
    assert.ok(new Set(s.requests.map((r) => r.kind)).size >= 2, `${s.suite}: mixed kinds`)
    assert.ok(new Set(s.requests.map((r) => r.status)).size >= 2, `${s.suite}: mixed statuses`)
    const hasNull = s.requests.some((r) =>
      ['kind', 'estimate_hours_upfront', 'owner_touches', 'lead_hours', 'merged_at'].some((k) => r[k] === null))
    assert.ok(hasNull, `${s.suite}: some nullable request fields are null`)
  }
})

test('R12/R17: the sample has a month with first_pass_rate null', () => {
  assert.ok(sample().suites.some((s) => s.months.some((m) => m.first_pass_rate === null)))
})

test('R12/R8: the titles:false sample suite has no title fields; the titles:true one uses an example domain', () => {
  const d = sample()
  for (const r of privateSuite(d).requests) for (const k of TITLE_KEYS) assert.equal(k in r, false, k)
  const pub = d.suites.find((s) => s.titles === true)
  assert.ok(pub.requests.some((r) => typeof r.title === 'string' && r.title))
  const links = pub.requests.flatMap((r) => [r.url, ...(r.prs ?? []), r.rework_of]).filter(Boolean)
  assert.ok(links.length > 0)
  for (const u of links) assert.match(u, /^https:\/\/([a-z0-9-]+\.)*example\.(com|org|net)\//, u)
})

test('R12: the sample is fictional (no real repos, GitHub links or suite names) and old enough to be stale', () => {
  const text = fs.readFileSync(path.join(dataDir, 'factory.json'), 'utf8')
  assert.doesNotMatch(text, /github\.com/i)
  assert.doesNotMatch(text, /FG-[A-Za-z]+|FutureGadget|collectibles|fg-collect/i)
  for (const s of sample().suites) {
    assert.ok(Date.parse(s.generated_at) < Date.parse('2026-12-16T00:00:00Z'), `${s.suite}: sample should look stale`)
  }
})
