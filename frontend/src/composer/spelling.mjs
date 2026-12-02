// R4 A21: offline spelling suggestions. Suggest only: nothing here changes the
// prompt. The owner accepts a suggestion explicitly; applySuggestion returns a
// new string and leaves the original untouched. No network, no third parties.
import { normalizeBrandTerms } from './brandTerms.mjs'
import { WORDS } from './words.mjs'

const DICTIONARY = new Set(WORDS)
const TOKEN = /[\p{L}][\p{L}'-]*/gu

// Restricted Damerau–Levenshtein (optimal string alignment) distance, capped.
export function editDistance(a, b, cap = 2) {
  if (Math.abs(a.length - b.length) > cap) return cap + 1
  const rows = [], n = a.length, m = b.length
  for (let i = 0; i <= n; i++) rows.push(new Array(m + 1).fill(0))
  for (let i = 0; i <= n; i++) rows[i][0] = i
  for (let j = 0; j <= m; j++) rows[0][j] = j
  for (let i = 1; i <= n; i++) {
    let best = Infinity
    for (let j = 1; j <= m; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1
      let v = Math.min(rows[i - 1][j] + 1, rows[i][j - 1] + 1, rows[i - 1][j - 1] + cost)
      if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1]) v = Math.min(v, rows[i - 2][j - 2] + 1)
      rows[i][j] = v
      best = Math.min(best, v)
    }
    if (best > cap) return cap + 1
  }
  return rows[n][m]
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
  for (const match of prompt.matchAll(TOKEN)) {
    const word = match[0]
    const lower = word.toLowerCase()
    if (lower.length < 3 || protectedWords.has(lower) || DICTIONARY.has(lower)) continue
    if (/\p{Lu}/u.test(word.slice(1))) continue // mixed-case names/brands: never flag
    const cap = lower.length <= 4 ? 1 : 2
    const scored = []
    for (const candidate of DICTIONARY) {
      const d = editDistance(lower, candidate, cap)
      if (d <= cap) scored.push([d, candidate])
    }
    if (!scored.length) continue
    scored.sort((x, y) => x[0] - y[0] || x[1].localeCompare(y[1]))
    results.push({ start: match.index, end: match.index + word.length, word,
      suggestions: scored.slice(0, 3).map(([, s]) => matchCase(word, s)) })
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
