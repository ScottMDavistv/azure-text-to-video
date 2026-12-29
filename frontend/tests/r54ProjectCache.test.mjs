import assert from 'node:assert/strict'
import test from 'node:test'
import { forgetProjects, readProjects, rememberProjects } from '../src/studioProjectCache.mjs'

const A = { id: '01234567-0123-4123-8123-0123456789ab', name: 'Preview', owner_id: 'x', short_description: 'private words' }
function store() {
  const kept = new Map()
  return { kept, get length() { return kept.size }, key: i => [...kept.keys()][i], getItem: k => kept.get(k) ?? null,
    setItem: (k, v) => kept.set(k, v), removeItem: k => kept.delete(k) }
}

test('only names and IDs are kept, for this account, and sign-out clears every account', () => {
  const s = store()
  rememberProjects(() => s, 'me', [A], A.id, 1000)
  assert.deepEqual(readProjects(() => s, 'me', 2000), { projects: [{ id: A.id, name: A.name }], selected: A.id })
  assert.ok(!JSON.stringify([...s.kept]).includes('private words'))
  assert.equal(readProjects(() => s, 'other', 2000), null)
  assert.equal(readProjects(() => s, null, 2000), null)
  rememberProjects(() => s, 'other', [A], '', 1000)
  s.setItem('unrelated', '1')
  forgetProjects(() => s)
  assert.deepEqual([...s.kept.keys()], ['unrelated'])
})

test('an old, damaged or blocked record is simply not used', () => {
  const s = store()
  rememberProjects(() => s, 'me', [A], 'not-there', 1000)
  assert.equal(readProjects(() => s, 'me', 2000).selected, '')
  assert.equal(readProjects(() => s, 'me', 1000 + 31 * 864e5), null)
  assert.equal(readProjects(() => s, 'me', 999), null)
  const key = [...s.kept.keys()][0]
  for (const bad of ['x', '[]', '{}', JSON.stringify({ at: 1000, projects: [] }), JSON.stringify({ at: 1000, projects: [{ id: 'x', name: 'y' }] }), 'x'.repeat(40000)]) {
    s.kept.set(key, bad)
    assert.equal(readProjects(() => s, 'me', 2000), null)
  }
  const blocked = () => { throw new Error('denied') }
  assert.equal(readProjects(blocked, 'me'), null)
  assert.doesNotThrow(() => { rememberProjects(blocked, 'me', [A], ''); forgetProjects(blocked) })
  rememberProjects(() => s, 'me', [], '')
  assert.equal(s.kept.size, 0)
})
