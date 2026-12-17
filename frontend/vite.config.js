import { defineConfig, loadEnv } from 'vite'
import process from 'node:process'
import react from '@vitejs/plugin-react'
import { pageHtml, siteFiles } from './scripts/site-files.mjs'

// The deployed origin from VITE_SITE_URL (e.g. https://example.com), or '': the absolute URLs in
// index.html, and the robots.txt and sitemaps of a build.
function siteUrl(mode) {
  const url = (loadEnv(mode, process.cwd(), 'VITE_').VITE_SITE_URL || '').trim().replace(/\/+$/, '')
  if (url && !/^https?:\/\/[^/]+$/.test(url)) throw new Error(`VITE_SITE_URL must be an origin like https://example.com, got ${url}`)
  return {
    name: 'site-url',
    transformIndexHtml: html => pageHtml(html, url),
    generateBundle() { for (const [fileName, source] of Object.entries(siteFiles(url))) this.emitFile({ type: 'asset', fileName, source }) },
  }
}

export default defineConfig(({ mode }) => ({
  plugins: [react(), siteUrl(mode)],
  server: {
    host: '127.0.0.1', port: 5175, strictPort: true,
    proxy: { '/api': { target: 'http://127.0.0.1:8008' } },
  },
}))
