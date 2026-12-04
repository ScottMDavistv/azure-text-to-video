export type SpellingItem = { start: number; end: number; word: string; suggestions: string[] }
export function editDistance(a: string, b: string, cap?: number): number
export function suggestSpelling(prompt: string, options?: { brandTerms?: string[] }): SpellingItem[]
export function applySuggestion(prompt: string, item: SpellingItem, replacement: string): string
