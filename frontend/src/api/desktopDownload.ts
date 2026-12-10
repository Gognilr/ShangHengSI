import { http } from './http'

export async function getDesktopDownloadUrl(): Promise<string | null> {
  const release = await http.get<{
    version?: unknown
    arch?: unknown
    package?: { filename?: unknown; url?: unknown }
  } | null>('/client/desktop-download', undefined, { silent401: true })
  const version = release?.version
  if (release?.arch !== 'windows-x86_64' || typeof version !== 'string' || !/^\d+\.\d+\.\d+$/.test(version)) return null

  const filename = `ShanghengSI-${version}-x64-setup.exe`
  const url = `/downloads/desktop/${filename}`
  return release.package?.filename === filename && release.package.url === url ? url : null
}
