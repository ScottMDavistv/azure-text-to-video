export type Language = 'en' | 'fr' | 'de' | 'it' | 'uk' | 'sv' | 'ja' | 'zh' | 'ko' | 'ar' | 'es'
export type Tone = 'calm' | 'warm' | 'lively'
export type Tones = Partial<Record<Language, Tone[]>>
export const TONES: Readonly<Record<Tone, string>>
export type Speaker = 'female' | 'male'
export type Position = 'top-left' | 'top-right' | 'center' | 'bottom-left' | 'bottom-right'
export type Appearance = { start_ms: number; end_ms: number; position: Position; width_percent: number; fade_in_ms: number; fade_out_ms: number; black_from_ms: number | null; black_to_ms: number | null }
export type LogoSettings = { image: string; appearances: Appearance[] }
export type VoiceSettings = { script: string; languages: { language: Language; voice: string }[]; scene_percent: number; captions: boolean; together?: true; tone?: Tone }
export type WordsTask = { task: 'translate'; script: string; to: Language[] } | { task: 'shorten'; script: string; language: Language; line: number; characters: number } | { task: 'logo'; description: string }
export type Ask = { kind: 'film' | 'stills' | 'voice' | 'words' | 'one'; from?: string; quote_id: string; logo: LogoSettings | null; voice: VoiceSettings | null; words: WordsTask | null }
export type Version = { id: string; video: string; kind: Ask['kind']; seconds: number; state: 'intent' | 'approved' | 'expired' | 'ready' | 'failed'; reason: string | null; createdAt: string; endedAt: string | null
  maxMicro: number; logo: LogoSettings | null; voice: VoiceSettings | null; words: { task: string } | null
  one: { from: string; languages: Language[]; captions: boolean } | null          // 5.5: every language of a finished voice-over in one file
  tooLong: TooLong[]; cuts: { appearance: number; at_ms: number }[]; hardToSee: { appearance: number; at_ms: number }[]; files: string[] }
export type TooLong = { language: Language; count: number; lines: { line: number; overMs: number }[] }
export type VersionMoney = { leftMicro: number; smallLeftMicro: number; dailyMicro: number; smallDailyMicro: number; storedShare: number }
/** High-definition voices the server offers, female and male. null: none. */
export type HdVoices = Partial<Record<Language, [string, string]>> | null
export type VersionList = { versions: Version[]; money: VersionMoney; asOf: string; hd: HdVoices; oneFile: boolean; safety: boolean; segments: boolean; work: boolean; amounts: boolean; keys: boolean; tones: Tones; filmMicro: number | null }
export type VersionView = { versions: Version[] | null; money: VersionMoney | null; problem: string; off?: boolean; hd?: HdVoices; oneFile?: boolean; safety?: boolean; segments?: boolean; work?: boolean; amounts?: boolean; keys?: boolean; tones?: Tones; filmMicro?: number | null }
export type VersionPreview = { before: string; digest: string; maxMicro: number; tooLong: TooLong[]; money: VersionMoney }
export type StoredLogo = { image: string; width: number; height: number }
export type ScriptLine = { shot: number | null; text: string }
export type ScriptDoc = { source: Language; lines: { shot: number | null; text: Partial<Record<Language, string>> }[] }
export type Captions = Partial<Record<Language, { vtt: string; srt: string }>>
export type Words = { task: 'translate'; lines: Partial<Record<Language, string[]>> } | { task: 'shorten'; line: string | null } | { task: 'logo'; appearances: Appearance[] | null }
  | { task: 'describe'; name: string | null; about: string | null }
export type OldPrompt = { prompt: string; sameLook: boolean }
export type AppearanceRow = { from: string; to: string; position: Position; size: number | string; fade: number | string; black: boolean }
export type Description = { name: string; about: string }
export const LANGUAGES: Readonly<Record<Language, string>>
export const SPEAKERS: Readonly<Record<Speaker, string>>
export const POSITIONS: Readonly<Record<Position, string>>
export const MAX_LOGO_BYTES: number
export const MAX_SCRIPT_CHARS: number
export const OPEN_WAIT_MS: number
export function voiceOf(language: Language, speaker: Speaker, hd?: HdVoices): string
export function speakingSeconds(language: Language, lines: string[]): number
export function readVersion(v: unknown): Version
export function readVersionList(v: unknown): VersionList
export function readVersionPreview(v: unknown, ask: Ask): VersionPreview
export function readLogo(v: unknown): StoredLogo
export function readScriptLines(v: unknown): ScriptLine[]
export function readKeptScript(v: unknown): string
export function readCaptions(v: unknown, id: string): Captions
export function readStills(v: unknown, id: string): { name: string; src: string }[]
export function readWords(v: unknown, id: string): Words
export function readOldPrompts(v: unknown, projectId: string, quoteId: string): OldPrompt[]
export function reasonText(code: string | null): string
export function reasonCode(code: string | null): string
export function ahead(versions: Version[], id: string): number | null
export function readMoney(value: unknown): VersionMoney
export function versionProblem(cause: unknown): string
export function smallUsd(micro: number): string
export function clock(seconds: number): string
export function parseClock(value: string, seconds: number): number | null
export function showClock(ms: number, seconds: number): string
export function shownVersions(versions: Version[], away?: ReadonlySet<string>): Version[]
export function versionTitle(v: Version): string
type FilmFacts = { film: { seconds: number; shot: number | null }[]; shotCount: number; sound: string | null }
export function videoFacts(build: FilmFacts): string
export function videoSeconds(build: { film: { seconds: number }[] }): number
export function dayTime(value: string | null): string
export function fileName(name: string, ending: string): string
export function newAppearance(seconds: number, atEnd?: boolean): AppearanceRow
export function appearanceToSend(row: AppearanceRow, seconds: number): Appearance
export function appearanceToShow(a: Appearance, seconds: number): AppearanceRow
export function openVersion(v: Version): boolean
export type VersionWatch = { refresh(): void; close(): void }
export function notTurnedOn(cause: unknown, reading?: boolean): boolean
export function createVersionWatch(options: { list: (signal: AbortSignal) => Promise<VersionList>; publish: (view: VersionView) => void
  setTimer?: (f: () => void, ms: number) => unknown; clearTimer?: (id: unknown) => void; visible?: () => boolean }): VersionWatch
export function finished(read: (id: string, signal?: AbortSignal) => Promise<Version>, id: string, options?: { signal?: AbortSignal; sleep?: (ms: number) => Promise<void>; wait?: number; waits?: (n: number, seen: Version | null) => void }): Promise<Version>
export type Descriptions = { feed(videos: string[], versions: Version[], more?: () => void): void; close(): void }
export function createDescriptions(options: { describe: (id: string) => Promise<Version>; words: (id: string) => Promise<Words>; publish: (names: Map<string, Description>) => void }): Descriptions
export type PlayerView = { key: string; busy: boolean; url: string | null; captions: string | null; notice: string }
export type Player = { clear(): void; load(key: string, get: (signal: AbortSignal) => Promise<{ video: Blob; captions?: Blob }>): Promise<void>; close(): void }
export function createPlayer(options: { publish: (view: PlayerView) => void; describe: (cause: unknown) => string; makeUrl?: (b: Blob) => string; revokeUrl?: (u: string) => void }): Player
export type DownloadLedger = { baseline(kind: string, ids: string[]): Promise<boolean>; claim(id: string): Promise<string | null>; done(id: string, mine: string): Promise<boolean>; release(id: string, mine: string): Promise<void>; mark(id: string): Promise<void>
  isOn(): Promise<boolean>; setOn(on: boolean): Promise<void>; close(): void }
export function openDownloadLedger(options: { owner: string; project: string; idb?: IDBFactory; now?: () => number; token?: () => string }): Promise<DownloadLedger | null>
export type AutoItem = { id: string; name: string; get: (signal: AbortSignal) => Promise<Blob> }
export type AutoDownload = { offer(kind: string, items: AutoItem[]): Promise<void>; mark(id: string): Promise<void>; idle(): Promise<void>; close(): void }
export function createAutoDownload(options: { ledger: Promise<DownloadLedger | null>; saveFile: (blob: Blob, name: string) => void; allowed?: () => Promise<boolean> }): AutoDownload
type SmallFilms = { preview(ask: Ask, signal?: AbortSignal): Promise<VersionPreview>; approve(ask: Ask, seen: VersionPreview, id: string, signal?: AbortSignal): Promise<Version>
  read(id: string, signal?: AbortSignal): Promise<Version> }
/** ``same``: exactly these settings are being made or were made already. */
export type Prepared = { ask: Ask; preview: VersionPreview; id: string; same: Version | null }
export function operationId(project: string, digest: string, n: number): Promise<string>
export function prepare(films: SmallFilms, project: string, ask: Ask, signal?: AbortSignal): Promise<Prepared>
export function approveOnce(films: Pick<SmallFilms, 'approve'>, ask: Ask, seen: VersionPreview, id: string, signal?: AbortSignal): Promise<Version>
export function smallTask(films: SmallFilms, project: string, ask: Ask, options?: { signal?: AbortSignal; sleep?: (ms: number) => Promise<void>; wait?: number; waits?: (n: number, seen: Version | null) => void; sent?: (id: string) => void }): Promise<Version>
export type WaitingApproval = { id: string; video: string; before: string }
export type Approvals = { start(): void; send(seen: Prepared): Promise<Version>; close(): void }
export function createApprovals(options: { films: SmallFilms & { list(signal?: AbortSignal): Promise<VersionList> }; storage: () => Storage; owner: string; project: string; publish: (waiting: WaitingApproval[]) => void; changed?: () => void
  listen?: (key: string, look: () => void) => () => void; sleep?: (ms: number) => Promise<void> }): Approvals
export function shorterBy(language: Language, words: string, overMs: number): number
