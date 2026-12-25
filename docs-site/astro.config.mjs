// Agent Debugger docs: an Astro Starlight site served at /docs/.
// The build goes to dist/docs/, so dist/ can be served as a site root:
// the web image copies dist/docs to /srv/docs and Caddy serves it.
import { defineConfig, passthroughImageService } from 'astro/config'
import starlight from '@astrojs/starlight'
import starlightLinksValidator from 'starlight-links-validator'
import { tokenThemes } from './src/code-themes.mjs'


export default defineConfig({
  // Production (the Vultr VM). Gives the sitemap and canonical URLs absolute addresses.
  site: 'https://ai-agent-debugger.duckdns.org',
  base: '/docs',
  outDir: './dist/docs',
  trailingSlash: 'ignore',
  // No raster images in the docs, so no sharp dependency.
  image: { service: passthroughImageService() },
  // theme.css imports the app's tokens from ../frontend; let the dev server read them.
  vite: { server: { fs: { allow: ['.', '../frontend/src/styles'] } } },
  integrations: [
    starlight({
      title: 'Agent Debugger',
      favicon: '/favicon.svg',
      // Page end: a page's own "Next" section, if it has one. No Starlight
      // previous/next pagination and no "Edit page" link on any page.
      pagination: false,
      pagefind: true,
      // Fails the build on a broken internal link or heading anchor.
      plugins: [starlightLinksValidator()],
      lastUpdated: false,
      customCss: [
        '@fontsource-variable/inter',
        '@fontsource/jetbrains-mono/400.css',
        './src/styles/theme.css',
      ],
      // The landing page's chrome (docs/frontend/landing-spec.md): its header, a
      // 1280 px frame with hairline column rules and a sticky sidebar, its footer,
      // and its theme pill on the app's own theme key.
      components: {
        Header: './src/components/Header.astro',
        PageFrame: './src/components/PageFrame.astro',
        MobileMenuFooter: './src/components/MobileMenuFooter.astro',
        ThemeProvider: './src/components/ThemeProvider.astro',
        ThemeSelect: './src/components/ThemeSelect.astro',
        // Mono kicker (sidebar section, or "Docs") above each page title.
        PageTitle: './src/components/PageTitle.astro',
      },
      // Code blocks: one framed card. A full-width title bar (sans 13, hairline
      // below, no tab shape) over the code (mono 13/22, token colours), no shadow.
      expressiveCode: {
        themes: tokenThemes(),
        minSyntaxHighlightingColorContrast: 0,
        // Long lines wrap instead of scrolling sideways (spec §4).
        defaultProps: { frame: 'code', wrap: true },
        styleOverrides: {
          borderRadius: '8px',
          borderWidth: '1px',
          borderColor: 'var(--color-border)',
          codeBackground: 'var(--adbg-surface-alt)',
          codeFontFamily: 'var(--font-mono)',
          codeFontSize: '13px',
          codeLineHeight: '22px',
          codePaddingBlock: '14px',
          codePaddingInline: '16px',
          uiFontFamily: 'var(--font-sans)',
          uiFontSize: '13px',
          // 13 px × 1.65 line height + 2 × 7 px ≈ a 36 px title bar.
          uiPaddingBlock: '7px',
          uiPaddingInline: '16px',
          frames: {
            frameBoxShadowCssValue: 'none',
            editorTabBarBackground: 'var(--adbg-code-header)',
            editorTabBarBorderColor: 'var(--color-border)',
            editorTabBarBorderBottomColor: 'var(--color-border)',
            editorTabBorderRadius: '0px',
            editorActiveTabBackground: 'transparent',
            editorActiveTabForeground: 'var(--color-text-secondary)',
            editorActiveTabBorderColor: 'transparent',
            editorActiveTabIndicatorTopColor: 'transparent',
            editorActiveTabIndicatorBottomColor: 'transparent',
            editorActiveTabIndicatorHeight: '0px',
            inlineButtonBackground: 'var(--color-bg)',
            inlineButtonForeground: 'var(--color-text-secondary)',
            inlineButtonBorder: 'var(--color-border)',
            inlineButtonBorderOpacity: '1',
            tooltipSuccessBackground: 'var(--color-success)',
            tooltipSuccessForeground: 'var(--color-bg)',
          },
        },
      },
      sidebar: [
        { label: 'Overview', link: '/' },
        { label: 'Get started', items: ['get-started/quickstart', 'get-started/instrument-an-agent'] },
        {
          label: 'Python SDK',
          items: ['sdk/automatic-tracing', 'sdk/trace-session', 'sdk/opentelemetry', 'sdk/capture-and-redaction'],
        },
        {
          label: 'Concepts',
          items: ['concepts/runs-and-spans', 'concepts/errors-and-retries', 'concepts/payloads'],
        },
        {
          label: 'Product',
          items: ['product/dashboard', 'product/tracing', 'product/trace-view', 'product/investigation', 'product/settings'],
        },
        {
          label: 'API reference',
          items: ['api/ingest', 'api/accounts', 'api/reading-runs', 'api/errors'],
        },
        {
          label: 'Self-hosting',
          items: ['self-hosting/docker-compose', 'self-hosting/configuration', 'self-hosting/upgrade-and-backup'],
        },
        { label: 'Limits and roadmap', link: '/limits/' },
      ],
    }),
  ],
})
