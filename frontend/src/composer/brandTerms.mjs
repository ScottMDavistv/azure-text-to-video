// R4 A21: owner-approved brand terms. These are never flagged or changed.
// Owner-maintained; the list below is a starting point. Matching ignores case.
export const DEFAULT_BRAND_TERMS = Object.freeze([
  'Starving Man Design', 'SMD', 'Video Render', 'Studio',
])

export function normalizeBrandTerms(terms = DEFAULT_BRAND_TERMS) {
  if (!Array.isArray(terms)) throw new TypeError('Brand terms must be a list')
  const words = new Set()
  for (const term of terms) {
    if (typeof term !== 'string' || !term.trim() || term.length > 80) {
      throw new TypeError('Each brand term must be 1–80 characters')
    }
    for (const word of term.toLowerCase().split(/[^\p{L}\p{N}'-]+/u)) if (word) words.add(word)
  }
  return words
}
