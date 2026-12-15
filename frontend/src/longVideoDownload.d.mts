export type DownloadView = {
  selected: string
  busy: boolean
  notice: { quote: string; text: string } | null
  video: { quote: string; url: string } | null
}
export type DownloadSlot = { select(value: string): void; reset(value: string): void; start(): Promise<void>; close(): void }
export function createDownloadSlot(options: {
  download: (quoteId: string, signal: AbortSignal) => Promise<Blob>
  describe: (cause: unknown) => string
  publish: (view: DownloadView) => void
  makeUrl?: (blob: Blob) => string
  revokeUrl?: (url: string) => void
}): DownloadSlot
