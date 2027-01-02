export interface Facts {
  version: string
  issuedAt: number | null
  signInTime: number | null
  signInTimeKind: 'missing' | 'whole number' | 'other'
  methods: string[] | null
  problems: string[]
}
export interface Point { text: string; ok: boolean }
export function facts(token: string): Facts
export function judge(runs: { before: Facts; renewed: Facts; again: Facts; pressedAt: number }): Point[]
export function verdict(points: Point[], sawSecondFactor: boolean | null): 'PASS' | 'HOLD'
