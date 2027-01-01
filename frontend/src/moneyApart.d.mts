export type MoneyState = 'held' | 'pending' | 'settled' | 'booked' | 'none' | 'review'
export interface Amounts { heldCents: number; bookedCents: number; billedCents: number }
export interface MoneyApart extends Amounts { id: string; asOf: string; maxCents: number; shots: (Amounts & { position: number; state: MoneyState })[] }
export const MONEY_WORDS: Readonly<Record<MoneyState, string>>
export function readMoneyApart(value: unknown, projectId: string, quoteId: string): MoneyApart
export function moneyText(money: MoneyApart): string
