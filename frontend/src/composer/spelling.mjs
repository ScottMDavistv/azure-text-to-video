// R4 A21: offline spelling suggestions. Suggest only: nothing here changes the
// prompt. The owner accepts a suggestion explicitly; applySuggestion returns a
// new string and leaves the original untouched. No network, no third parties.
import { normalizeBrandTerms } from './brandTerms.mjs'
import { WORDS } from './words.mjs'

const DICTIONARY = new Set(WORDS)
// Bucket by length so each unknown word is compared only with candidates
// whose length is within the edit cap (keeps a 2,000-character prompt fast).
// Buckets keyed by length and first letter. A candidate is considered only if
// its first letter matches the word's first or second letter (covers the usual
// typos, including a transposed or dropped first letter, at 1/13 of the cost).
const BUCKETS = new Map()
for (const word of WORDS) {
  const key = word.length + ':' + word[0]
  if (!BUCKETS.has(key)) BUCKETS.set(key, [])
  BUCKETS.get(key).push(word)
}
const MAX_UNKNOWN = 80
const TOKEN = /[\p{L}][\p{L}'-]*/gu
const MAX_FLAGGED = 25

// Restricted Damerau–Levenshtein (optimal string alignment) distance, capped,
// with three rolling rows (no per-call 2-D allocation).
export function editDistance(a, b, cap = 2) {
  const n = a.length, m = b.length
  if (Math.abs(n - m) > cap) return cap + 1
  let prev2 = new Int32Array(m + 1), prev = new Int32Array(m + 1), row = new Int32Array(m + 1)
  for (let j = 0; j <= m; j++) prev[j] = j
  for (let i = 1; i <= n; i++) {
    row[0] = i
    let best = i
    for (let j = 1; j <= m; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1
      let v = Math.min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + cost)
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) v = Math.min(v, prev2[j - 2] + 1)
      row[j] = v
      if (v < best) best = v
    }
    if (best > cap) return cap + 1
    const spare = prev2; prev2 = prev; prev = row; row = spare
  }
  return prev[m]
}

// Tie-break equal distances: same letters (a swap) first, then a candidate that
// extends the typed word (a dropped letter), then everything else.
function likeness(word, candidate) {
  const sorted = w => [...w].sort().join('')
  if (sorted(word) === sorted(candidate)) return 0
  if (candidate.startsWith(word) || word.startsWith(candidate.slice(0, -1))) return 1
  return 2
}

function matchCase(word, replacement) {
  if (word === word.toUpperCase()) return replacement.toUpperCase()
  if (word[0] === word[0].toUpperCase()) return replacement[0].toUpperCase() + replacement.slice(1)
  return replacement
}

// Returns [{ start, end, word, suggestions: [..] }]. Never mutates input.
export function suggestSpelling(prompt, { brandTerms } = {}) {
  if (typeof prompt !== 'string') throw new TypeError('Prompt must be text')
  const protectedWords = normalizeBrandTerms(brandTerms)
  const results = []
  let unknown = 0
  for (const match of prompt.matchAll(TOKEN)) {
    const word = match[0]
    const lower = word.toLowerCase()
    if (lower.length < 3 || protectedWords.has(lower) || DICTIONARY.has(lower)) continue
    if (/\p{Lu}/u.test(word.slice(1))) continue // mixed-case names/brands: never flag
    if (/['-]/.test(word)) continue // contractions, possessives, hyphenated words
    if (++unknown > MAX_UNKNOWN) break
    const cap = lower.length <= 4 ? 1 : 2
    const scored = []
    const firsts = new Set([lower[0], lower[1]])
    for (let length = lower.length - cap; length <= lower.length + cap; length++) {
      for (const first of firsts) {
        for (const candidate of BUCKETS.get(length + ':' + first) ?? []) {
          const d = editDistance(lower, candidate, cap)
          if (d <= cap) scored.push([d, likeness(lower, candidate), candidate])
        }
      }
    }
    if (!scored.length) continue
    scored.sort((x, y) => x[0] - y[0] || x[1] - y[1] || x[2].localeCompare(y[2]))
    results.push({ start: match.index, end: match.index + word.length, word,
      suggestions: scored.slice(0, 3).map(([, , s]) => matchCase(word, s)) })
    if (results.length >= MAX_FLAGGED) break
  }
  return results
}

// Pure: the owner's explicit acceptance of one suggestion for one occurrence.
export function applySuggestion(prompt, item, replacement) {
  if (prompt.slice(item.start, item.end) !== item.word) {
    throw new Error('The prompt changed since the suggestion was made')
  }
  if (!item.suggestions.includes(replacement)) throw new Error('Not an offered suggestion')
  return prompt.slice(0, item.start) + replacement + prompt.slice(item.end)
}
