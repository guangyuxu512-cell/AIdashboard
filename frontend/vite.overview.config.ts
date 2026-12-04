import { fileURLToPath, URL } from 'node:url'
import vue from '@vitejs/plugin-vue'
import { defineConfig, type Plugin } from 'vite'

import { isOverviewReleaseAsset, overviewReleaseMeta } from './overview/model/release-manifest'

const releaseManifest: Plugin = {
  name: 'mirageagent-release-manifest',
  apply: 'build',
  transformIndexHtml: {
    order: 'post',
    handler(_html, { bundle }) {
      const assets = Object.keys(bundle ?? {})
        .map((name) => '/' + name)
        .filter(isOverviewReleaseAsset)
        .sort()
      return [{
        tag: 'meta',
        attrs: { name: overviewReleaseMeta, content: assets.join(' ') },
        injectTo: 'head',
      }]
    },
  },
}

export default defineConfig({
  root: fileURLToPath(new URL('./overview', import.meta.url)),
  envDir: fileURLToPath(new URL('.', import.meta.url)),
  plugins: [vue(), releaseManifest],
  resolve: { alias: { '@': fileURLToPath(new URL('./src', import.meta.url)) } },
})
