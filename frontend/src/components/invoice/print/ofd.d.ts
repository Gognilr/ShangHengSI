export function readOfd(zip: unknown, signal: AbortSignal): Promise<{
  widthMm: number
  heightMm: number
  svg: string
}[]>
