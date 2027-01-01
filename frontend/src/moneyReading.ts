import { createContext } from 'react'
import type { MoneyApart } from './moneyApart.mjs'
import type { WorkApi } from './workIds.mjs'

/** R188: how the amounts of one video are read, or null when this Studio has them switched off. */
export const MoneyReading = createContext<((quoteId: string, signal: AbortSignal) => Promise<MoneyApart | null>) | null>(null)

/** R242: how the approved work is read, or null when this Studio has it switched off. */
export const WorkReading = createContext<WorkApi | null>(null)
