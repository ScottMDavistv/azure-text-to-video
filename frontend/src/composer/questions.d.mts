export type FocusedQuestion = { id: string; text: string }
export function focusedQuestions(prompt: string, plan: { paid: boolean; duration_s: number; estimated_cents: number; segments?: number[] }): FocusedQuestion[]
