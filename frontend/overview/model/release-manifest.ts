export const overviewReleaseMeta = 'mirageagent-release-assets'

const releaseAsset = /^\/assets\/[\w.-]+-[\w-]{8,}\.(?:js|css)$/

export function isOverviewReleaseAsset(path: string): boolean {
  return releaseAsset.test(path)
}

export function readOverviewRelease(document: Document) {
  const manifest = document.querySelector<HTMLMetaElement>(
    'meta[name="' + overviewReleaseMeta + '"]',
  )
  if (!manifest?.content.trim() || !document.getElementById('app')) return

  const assets = [...new Set(manifest.content.trim().split(/\s+/))].sort()
  if (assets.length > 64 || !assets.every(isOverviewReleaseAsset)) return

  const script = document
    .querySelector('script[type="module"][src]')
    ?.getAttribute('src')
  if (!script || !/^\/assets\/index-[\w-]{8,}\.js$/.test(script) || !assets.includes(script))
    return

  const links = document.querySelectorAll('link[rel="stylesheet"], link[rel="modulepreload"]')
  if ([...links].some((link) => !assets.includes(link.getAttribute('href') ?? ''))) return

  return { id: assets.join(' '), assets }
}
