export type FocusedQuestion = { id: string; text: string; material: boolean; defaultLabel?: string }
export type QuestionResponse = 'answered' | 'accepted-default' | 'skipped'
export const PROFILE_CAPABILITIES: Readonly<Record<string, Readonly<{ duration: boolean; aspect: boolean; style: boolean; scenes: boolean }>>>
export function focusedQuestions(prompt: string, plan: { profile: string; paid: boolean; duration_s: number; estimated_cents: number; segments?: number[] }): FocusedQuestion[]
export function answersKey(job: { job_id: string; draft_version?: number }): string
export function readyToConfirm(questions: FocusedQuestion[], responses: ReadonlyMap<string, QuestionResponse> | Record<string, QuestionResponse>): boolean
export function openQuestions(questions: FocusedQuestion[], responses: ReadonlyMap<string, QuestionResponse> | Record<string, QuestionResponse>): FocusedQuestion[]
