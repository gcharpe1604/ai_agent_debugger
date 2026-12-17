import { useEffect } from 'react'
import { Menu, MenuContent, MenuItem, MenuTrigger } from '../../components/ui/Menu.jsx'
import { useFixedTheme } from '../../app/preferences.js'
import { Wordmark } from '../../components/Brand.jsx'
import { accountHref } from '../../app/routes.jsx'
import { inPageLink, scrollToId } from './inPage.js'
import LandingPage from './LandingPage.jsx'
import { GitHubLink } from './parts.jsx'
import { DOCS, PYPI_URL, REPO_URL } from './site.js'
import './landing.css'
import './landing-sections.css'

const newTab = <span className="sr-only"> (opens in a new tab)</span>

// The public landing page. `signedIn` swaps Sign in / Get started for one link to the
// dashboard; nothing here waits for the session check. The page is always dark.
// `section`: the ID of the section the address asks for, if any.
export default function PublicSite({ section, dashboard, signedIn }) {
  useFixedTheme('dark')
  useEffect(() => { document.title = 'Agent Debugger: trace and debug Python AI agents' }, [])
  useEffect(() => { if (section) scrollToId(section, { behavior: 'instant' })?.focus({ preventScroll: true }) }, [section])
  const toTop = event => { event.preventDefault(); scrollToId('public-top') }
  return <div id="public-top" className="public-site">
    <a className="skip-link" href="#public-main" onClick={event => { event.preventDefault(); document.getElementById('public-main')?.focus() }}>Skip to content</a>
    <header className="lp-nav">
      <div className="lp-wrap lp-nav-inner">
        <Wordmark label="agent-debugger home" onClick={toTop}/>
        <nav className="lp-nav-links lp-wide" aria-label="Site">
          <a href={DOCS.home}>Docs</a>
          <a {...inPageLink('quickstart')}>Quickstart</a>
          <GitHubLink>GitHub</GitHubLink>
        </nav>
        {signedIn
          ? <a className="lp-button is-primary" href={dashboard} aria-label="Open dashboard"><span className="lp-wide">Open dashboard</span><span className="lp-narrow">Dashboard</span></a>
          : <><a className="lp-nav-signin lp-wide" href={accountHref('login')}>Sign in</a><a className="lp-button is-primary" href={accountHref('register')}>Get started</a></>}
        {/* Under 768 px the links move into this menu. */}
        <Menu>
          <MenuTrigger><button type="button" className="lp-menu-button lp-narrow" aria-label="Menu">
            <svg viewBox="0 0 16 16" width="16" height="16" aria-hidden="true"><path d="M2 4h12M2 8h12M2 12h12" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/></svg>
          </button></MenuTrigger>
          <MenuContent align="end" className="public-menu">
            <MenuItem asChild><a href={DOCS.home}>Docs</a></MenuItem>
            {/* After the menu has closed and put focus back on its button. */}
            <MenuItem onSelect={() => requestAnimationFrame(() => scrollToId('quickstart'))}>Quickstart</MenuItem>
            <MenuItem asChild><a href={REPO_URL} target="_blank" rel="noreferrer">GitHub{newTab}</a></MenuItem>
            {!signedIn && <MenuItem asChild><a href={accountHref('login')}>Sign in</a></MenuItem>}
          </MenuContent>
        </Menu>
      </div>
    </header>
    <main id="public-main" tabIndex="-1" className="public-main">
      <LandingPage cta={<a className="lp-button is-primary" data-field="solid" href={signedIn ? dashboard : accountHref('register')}>{signedIn ? 'Open dashboard' : 'Get started'}</a>}/>
    </main>
    <footer className="lp-footer">
      <div className="lp-wrap">
        <Wordmark onClick={toTop}/>
        <a href={DOCS.home}>Docs</a>
        <a href={REPO_URL} target="_blank" rel="noreferrer">GitHub{newTab}</a>
        <a href={PYPI_URL} target="_blank" rel="noreferrer">PyPI{newTab}</a>
        <span>Apache-2.0</span><span>© 2026 Govind Charpe</span>
      </div>
    </footer>
  </div>
}
