// What the build derives from VITE_SITE_URL, the deployed origin (https://example.com) or ''. Used by vite.config.js.

// index.html: __SITE_URL__ becomes the origin. The canonical link and og:url need one, so without it they go.
export function pageHtml(html, url) {
  const page = url ? html : html.replace(/^.*(?:rel="canonical"|property="og:url").*\r?\n/gm, '')
  return page.replaceAll('__SITE_URL__', url)
}

const XML = '<?xml version="1.0" encoding="UTF-8"?>\n', SCHEMA = 'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
// File name -> content, at the site root. A sitemap holds absolute URLs only, so without an origin there is none.
// The docs build writes /docs/sitemap-0.xml; an index may not list another index, so not its sitemap-index.xml.
export function siteFiles(url) {
  const robots = 'User-agent: *\nAllow: /\nDisallow: /api/\n'
  if (!url) return { 'robots.txt': robots }
  return {
    'robots.txt': `${robots}\nSitemap: ${url}/sitemap.xml\n`,
    'sitemap.xml': `${XML}<sitemapindex ${SCHEMA}>\n${['/sitemap-landing.xml', '/docs/sitemap-0.xml'].map(path => `  <sitemap><loc>${url}${path}</loc></sitemap>\n`).join('')}</sitemapindex>\n`,
    'sitemap-landing.xml': `${XML}<urlset ${SCHEMA}>\n  <url><loc>${url}/</loc></url>\n</urlset>\n`,
  }
}
