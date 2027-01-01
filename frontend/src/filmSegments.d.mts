export type Clip = { position: number; seconds: number; state: 'saved' | 'binned' | 'gone' | 'missing' | 'not_saved'; bytes: number | null; savedAt: string | null; until: string | null }
export type SegmentVideo = { id: string; at: string | null; clips: number; binned: number; bytes: number }
export type SegmentList = { bytes: number; leftOut: number; noFiles: boolean; ledgerCut: boolean; videos: SegmentVideo[] }
export type Uses = { inUse: boolean; confirm: string; usedBy: { id: string; at: string | null }[] }
export type SegmentsApi = {
  list(signal?: AbortSignal): Promise<SegmentList>
  video(quoteId: string, signal?: AbortSignal): Promise<Clip[]>
  uses(quoteId: string, position: number, signal?: AbortSignal): Promise<Uses>
  toBin(quoteId: string, position: number, confirm: string, signal?: AbortSignal): Promise<Clip>
  back(quoteId: string, position: number, signal?: AbortSignal): Promise<Clip>
  file(quoteId: string, position: number, signal?: AbortSignal): Promise<Blob>
}
export function readSegmentList(v: unknown, projectId: string): SegmentList
export function readClip(v: unknown): Clip
export function readVideoSegments(v: unknown, quoteId: string): Clip[]
export function readUses(v: unknown, quoteId: string, position: number): Uses
export function readChanged(v: unknown, quoteId: string, position: number): Clip
export function size(bytes: number): string
export function daysLeft(until: string, now?: number): number
export function clipState(clip: Clip, now?: number): string
export function segmentProblem(cause: unknown): string
export function segmentsApi(request: (path: string, options?: object) => Promise<unknown>, projectId: string, video: object): SegmentsApi
