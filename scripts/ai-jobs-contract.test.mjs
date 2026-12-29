// Acceptance tests for docs/ai-jobs-contract.md: the free AI type (`open-weight`) section.
//   node --test scripts/ai-jobs-contract.test.mjs
// Requirement numbers (R1..R10) refer to the change's requirements.md.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const docPath = 'docs/ai-jobs-contract.md'
const doc = fs.readFileSync(path.join(root, docPath), 'utf8')

// The new section: a "## N. ... open-weight ..." heading up to the next "## " heading.
function section() {
  const m = doc.match(/^## \d+\.[^\n]*open-weight[^\n]*\n([\s\S]*?)(?=^## |(?![\s\S]))/m)
  return m ? m[0] : ''
}
const sec = section()
const flat = sec.replace(/\s+/g, ' ')

test('R1: a dedicated open-weight section exists', () => {
  assert.ok(sec.length > 200, 'no "## N. ... open-weight" section found')
})

test('R1: says open-weight never uses Claude and never costs money', () => {
  assert.match(flat, /never (runs on |uses )?Claude/i)
  assert.match(flat, /never (costs?|uses?) (any )?money|never costs money/i)
})

test('R2: failed job is never silently sent to Claude; three allowed responses', () => {
  assert.match(flat, /must not (quietly|silently) send/i)
  assert.match(flat, /couldn't do this now/i)
  assert.match(flat, /tr(y|ies) again later/i)
  assert.match(flat, /button/i)
  assert.match(flat, /on purpose|by choice/i)
})

test('R3: pick conditions and three examples', () => {
  assert.match(flat, /short text/i)
  assert.match(flat, /clear right answer/i)
  assert.match(flat, /easy to spot|easily spot/i)
  assert.match(flat, /undo/i)
  assert.match(flat, /tidy a title/i)
  assert.match(flat, /tag a note/i)
  assert.match(flat, /summari[sz]e a public page/i)
})

test('R4: do-not-use list', () => {
  for (const re of [/price/i, /trade/i, /spends? money/i, /without the owner's click|without a click/i,
    /deletes?/i, /private code/i, /customer details/i, /finances/i, /photos/i]) {
    assert.match(flat, re, String(re))
  }
})

test('R5: pool checks format only; app validates (allowed list, range, name exists)', () => {
  assert.match(flat, /format/i)
  assert.match(flat, /not (that|whether) (the answer|it) is true|does not check that the answer is true/i)
  assert.match(flat, /allowed list/i)
  assert.match(flat, /range/i)
  assert.match(flat, /(name|quoted name)[^.]*exists/i)
})

test('R6: nothing waits on an open-weight result', () => {
  assert.match(flat, /no user action/i)
  assert.match(flat, /page load/i)
  assert.match(flat, /schedule/i)
  assert.match(flat, /other job/i)
  assert.match(flat, /block|wait/i)
})

test('R7: ready-made feature-request line appears exactly once, inside the new section', () => {
  const line = "Use the free AI type; don't use Claude for this."
  assert.equal(doc.split(line).length - 1, 1)
  assert.ok(sec.includes(line), 'line must be in the open-weight section')
  assert.match(sec, /feature request/i)
})

test('R8: table with Job / Type to use / Why, open-weight and non-open-weight rows', () => {
  const rows = sec.split('\n').filter((l) => l.trim().startsWith('|'))
  assert.ok(rows.length >= 6, 'table too short')
  assert.match(rows[0], /^\|\s*Job\s*\|\s*Type to use\s*\|\s*Why\s*\|\s*$/i)
  const body = rows.slice(2)
  const ow = body.filter((r) => /`open-weight`/.test(r.split('|')[2] || ''))
  const other = body.filter((r) => !/`open-weight`/.test(r.split('|')[2] || ''))
  assert.ok(ow.length >= 1, 'need an open-weight row')
  assert.ok(other.length >= 4, 'need rows where Claude or no AI is required')
  const t = rows.join('\n')
  for (const re of [/tidy a title/i, /tag a note/i, /summari[sz]e a public page/i, /price/i, /trade/i,
    /delete/i, /photos/i]) assert.match(t, re, String(re))
  assert.match(other.join('\n'), /Claude|No AI/)
})

test('R9: rule 3.1 points to the new section and drops the loose wording', () => {
  assert.doesNotMatch(doc, /wherever its quality is acceptable/i)
  const m = doc.match(/^1\. \*\*Cheapest model[\s\S]*?(?=^2\. )/m)
  assert.ok(m, 'rule 3.1 not found')
  assert.match(m[0], /open-weight/)
  assert.match(m[0], /section 4|\(#\d+-[a-z-]*open-weight[a-z-]*\)/i)
  assert.match(m[0], /never allowed|only for jobs that fit/i)
})

test('R9: rule 3.2 fallback does not permit a silent switch to Claude', () => {
  const m = doc.match(/^2\. \*\*Budgets\.[\s\S]*?(?=^3\. )/m)
  assert.ok(m, 'rule 3.2 not found')
  assert.match(m[0].replace(/\s+/g, ' '), /never a silent switch to Claude/i)
})

test('R9: existing sections are kept and renumbered after the new one', () => {
  assert.match(doc, /^## \d+\. Rules for apps/m)
  assert.match(doc, /^## 5\. Getting a new app onto the pool/m)
  assert.match(doc, /^## 6\. The job ledger/m)
  assert.match(doc, /\(or an open-weight model\)/)
  assert.match(doc, /open-weight:<provider>/)
})

test('existing contract content stays', () => {
  assert.match(doc, /^# AI jobs contract/m)
  assert.match(doc, /^## 2\./m)
  assert.match(doc, /\*\*Keep the meta\.\*\*/)
  assert.match(doc, /\*\*No user data in metadata\.\*\*/)
})

test('public site: new section has no hosts, addresses, keys, providers or app names', () => {
  const bad = [/\b\d{1,3}(\.\d{1,3}){3}\b/, /\bCT ?\d+/, /claude-workernode/i, /OpenRouter/i, /Ollama/i,
    /https?:\/\//i, /sk-[A-Za-z0-9]/, /fg-collect/i, /market-tracker/i, /grading-predictor/i, /pregrader/i,
    /\$\d/, /\b\d+(\.\d+)?\s?%/, /\.(lan|local|internal)\b/i]
  assert.ok(sec.length > 0, 'section missing')
  for (const re of bad) assert.doesNotMatch(sec, re, String(re))
})
