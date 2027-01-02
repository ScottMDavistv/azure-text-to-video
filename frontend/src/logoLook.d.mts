import type { Position } from './filmVersions.mjs'
export type Box = { x: number; y: number; width: number; height: number }
export const STAGE: Readonly<{ width: number; height: number }>
export function treatPixels(pixels: Uint8ClampedArray, width: number, height: number, how: { remove_background: boolean; white: boolean }): { pixels: Uint8ClampedArray<ArrayBuffer>; clear: boolean; busy: boolean; box: boolean }
export function shownPart(pixels: Uint8ClampedArray, width: number, height: number): Box | null
export function placedLogo(logo: { width: number; height: number }, percent: number, position: Position): Box | null
