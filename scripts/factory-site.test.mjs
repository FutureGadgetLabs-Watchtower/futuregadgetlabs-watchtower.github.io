// Acceptance tests for the Factory view's wiring: types, data bundle, route, lazy chunk, README.
// Source-level checks (the site has no DOM test setup); the build gate covers type correctness.
//   node --test scripts/factory-site.test.mjs
// The chunk test needs `npm run build` first and fails if dist/ is missing.
// Requirement numbers refer to the change's requirements.md.
import { test } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const src = (p) => fs.readFileSync(path.join(root, p), 'utf8')
const exists = (p) => fs.existsSync(path.join(root, p))

test('R10: types.ts has FactoryData and its sub-types', () => {
  const t = src('src/types.ts')
  for (const name of ['FactoryData', 'FactorySuite', 'FactoryRequest', 'FactoryMonth', 'FactoryDay', 'FactorySpend']) {
    assert.match(t, new RegExp(`export (interface|type) ${name}\\b`), name)
  }
  assert.match(t, /status:\s*'ok'\s*\|\s*'missing'|status:\s*'missing'\s*\|\s*'ok'/)
})

test('R10: data.ts bundles factory.json, lists it in syncTimes and mockByRoute', () => {
  const d = src('src/data.ts')
  assert.match(d, /from '\.\.\/data\/factory\.json'/)
  assert.match(d, /file:\s*'factory\.json'/)
  assert.match(d, /factory:\s*mock\(/)
})

test('R15: route "factory" labelled "Factory" with the next code number', () => {
  const r = src('src/lib/route.ts')
  assert.match(r, /\{\s*id:\s*'factory',\s*label:\s*'Factory',\s*code:\s*'06'\s*\}/)
  // existing routes stay
  for (const id of ['health', 'velocity', 'architecture', 'roadmap', 'ai']) assert.match(r, new RegExp(`id: '${id}'`))
})

test('R15: App.tsx lazy-loads the Factory view and renders it on #/factory', () => {
  const a = src('src/App.tsx')
  assert.match(a, /lazy\(\(\)\s*=>\s*import\('\.\/views\/Factory'\)/)
  assert.match(a, /route === 'factory'/)
  assert.doesNotMatch(a, /^import .*\.\/views\/Factory/m, 'Factory must not be imported eagerly')
})

test('R15: the build emits a separate Factory chunk', () => {
  const dir = path.join(root, 'dist', 'assets')
  assert.ok(fs.existsSync(dir), 'run `npm run build` first')
  assert.ok(fs.readdirSync(dir).some((f) => /^Factory-.*\.js$/.test(f)), fs.readdirSync(dir).join(', '))
})

test('spec: src/lib/factory.ts imports only types (so node --test can load it)', () => {
  assert.ok(exists('src/lib/factory.ts'))
  const lines = src('src/lib/factory.ts').split('\n').filter((l) => /^\s*import\b/.test(l))
  for (const l of lines) assert.match(l, /^\s*import type\b/, l)
})

test('R16/R20/R21/R22: Factory view has the suite filter, safe links, badges and method', () => {
  assert.ok(exists('src/views/Factory.tsx'))
  const v = src('src/views/Factory.tsx')
  assert.match(v, /All suites/)
  assert.match(v, /from '\.\.\/lib\/factory'/)
  assert.match(v, /safeLink\(/, 'links go through safeLink')
  assert.doesNotMatch(v, /github\.com/i, 'the view never builds GitHub links itself')
  assert.match(v, /StatusBadge/)
  assert.match(v, /MISSING/)
  assert.match(v, /\.method\b/)
  assert.match(v, /export function Factory\b|export const Factory\b/)
})

test('R14: the AI view copy names the factory ledgers as a token source', () => {
  assert.match(src('src/views/AiUsage.tsx'), /factor(y|ies)/i)
})

test('R23: README mentions factory.json, #/factory and the titles privacy rule', () => {
  const r = src('README.md')
  assert.match(r, /factory\.json/)
  assert.match(r, /#\/factory/)
  assert.match(r, /titles/)
  assert.match(r, /factory_ledgers/)
})

test('R1: the config example documents factory_ledgers', () => {
  const ex = JSON.parse(src('collector/watchtower.config.example.json'))
  assert.ok(Array.isArray(ex.factory_ledgers))
  const doc = ex.factory_ledgers.find((e) => e._comment)?._comment ?? ''
  for (const k of ['remote', 'ref', 'path', 'titles', 'ssh_key', 'account', 'project']) assert.match(doc, new RegExp(k), k)
})
