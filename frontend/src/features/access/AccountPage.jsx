import { useEffect, useRef, useState } from 'react'
import { accountHref, runsHref, safeReturn } from '../../app/routes.jsx'
import { failureKind } from '../../data/accessAdapters.js'
import { useTheme } from '../../app/preferences.js'
import { ThemeToggle, Wordmark } from '../../components/Brand.jsx'
import AccessState from './AccessState.jsx'
import ApiKeyReveal from './ApiKeyReveal.jsx'
import { DURABLE_PROJECT } from '../../data/durableRepository.js'
import Icon from '../../components/Icon.jsx'
import './access.css'

function Field({ id, label, hint, error, children }) {
  return <div className="auth-field">
    <label htmlFor={id}>{label}</label>
    {children}
    {error ? <p id={`${id}-error`} className="auth-field-error">{error}</p> : hint && <p id={`${id}-hint`} className="auth-field-hint">{hint}</p>}
  </div>
}

function PasswordInput({ id, value, onChange, visible, onToggle, busy, error, hint, inputRef, autocomplete }) {
  const action = `${visible ? 'Hide' : 'Show'} password`
  const described = error ? `${id}-error` : hint ? `${id}-hint` : undefined
  return <div className="auth-password" data-invalid={!!error}>
    <input ref={inputRef} id={id} type={visible ? 'text' : 'password'} autoComplete={autocomplete} required value={value} readOnly={busy} onChange={onChange} aria-invalid={!!error} aria-describedby={described}/>
    <button type="button" disabled={busy} aria-label={action} aria-controls={id} aria-pressed={visible} title={action} onClick={onToggle}><Icon name={visible ? 'eye-off' : 'eye'}/></button>
  </div>
}

const failureText = {
  credentials: 'Incorrect email or password. Your password has been cleared.',
  unavailable: 'The backend did not answer. Check that it is running, then try again. Your password has been cleared.',
}

// Right-hand panel from 1024 px: the product itself, as on the landing page.
// The image loads lazily, so narrow screens (panel hidden) never fetch it.
function Showcase() {
  const { resolved } = useTheme()
  return <aside className="auth-showcase" aria-hidden="true">
    <div className="auth-showcase-text">
      <p className="auth-showcase-title">Find the step that failed.</p>
      <p>Every model call, tool call and retry from your agent, recorded as one trace you can open and read.</p>
    </div>
    <div className="auth-showcase-shot"><img src={`/landing/auth-trace-${resolved}.webp`} width="1388" height="1034" alt="" loading="lazy" decoding="async"/></div>
  </aside>
}

export default function AccountPage({ route, adapter, onSignedIn }) {
  // A connected adapter talks to the durable backend; the disconnected one only previews the forms.
  const connected = adapter.mode === 'durable'
  const target = safeReturn(new URLSearchParams(route.search).get('returnTo'))
  const register = route.account === 'register'
  const [name, setName] = useState(''), [email, setEmail] = useState(''), [password, setPassword] = useState(''), [visible, setVisible] = useState(false)
  const [issuedKey, setIssuedKey] = useState(null)
  const [errors, setErrors] = useState({}), [message, setMessage] = useState(''), [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState(null)
  const main = useRef(null), nameInput = useRef(null), emailInput = useRef(null), passwordInput = useRef(null)
  const active = useRef(true), submitting = useRef(false), controller = useRef(null)
  useEffect(() => {
    if (route.account === 'login' || route.account === 'register') (register ? nameInput : emailInput).current?.focus()
    document.title = `${register ? 'Sign up' : route.account === 'login' ? 'Sign in' : route.account === 'session-expired' ? 'Session expired' : 'Access denied'} · Agent Debugger`
    active.current = true
    return () => { active.current = false; controller.current?.abort() }
  }, [register, route.account])

  async function submit(event) {
    event.preventDefault()
    if (submitting.current) return
    const next = {}
    if (register && !name.trim()) next.name = 'Enter your name.'
    else if (register && name.trim().length > 80) next.name = 'Use 80 characters or fewer.'
    if (!email.trim()) next.email = 'Enter your email address.'
    else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) next.email = 'Enter a valid email address.'
    if (!password) next.password = 'Enter your password.'
    else if (register && password.length < 8) next.password = 'Use at least 8 characters.'
    setErrors(next); setMessage('')
    const fields = { name: nameInput, email: emailInput, password: passwordInput }
    if (Object.keys(next).length) { fields[Object.keys(next)[0]].current?.focus(); return }
    submitting.current = true; setBusy(true); controller.current = new AbortController()
    try {
      const signal = controller.current.signal
      const result = await adapter[register ? 'register' : 'signIn']({ ...(register ? { name: name.trim() } : {}), email: email.trim(), password, signal })
      if (!connected) {
        // The disconnected preview never turns a fulfilled call into a session.
        if (active.current) setMessage('Account access is not connected. No signed-in session has been established.')
      } else if (register) {
        // The key is shown once from component state; the session cookie is already set.
        onSignedIn?.(result.user)
        if (active.current) setIssuedKey(result.apiKey)
      } else {
        // Trust the session only once the backend names its user.
        const session = await adapter.readSession({ signal })
        if (session.state !== 'signed-in') throw Object.assign(new Error('No session'), { kind: 'cookie' })
        onSignedIn?.(session.user)
        window.location.hash = new URLSearchParams(route.search).has('returnTo') ? target : runsHref(DURABLE_PROJECT)
      }
    } catch (error) {
      if (!active.current || error?.name === 'AbortError') return
      const kind = error?.kind
      if (kind === 'validation' && error.fields && Object.keys(error.fields).length) {
        // 409 / 422: our own message on the field the server named.
        setErrors(error.fields)
        const first = ['name', 'email', 'password'].find(field => error.fields[field])
        if (first) fields[first].current?.focus()
      } else if (connected && register && kind === 'forbidden') setMessage('Sign-up is turned off on this server. Ask its administrator to create your account.')
      else if (kind === 'cookie') setMessage('Signed in, but the browser did not keep the session cookie. Allow cookies for this site and try again.')
      else if (failureText[kind]) setMessage(failureText[kind])
      else if (kind === 'expired' || kind === 'forbidden') setFailure(failureKind(error))
      else setMessage(kind === 'disconnected' ? `${register ? 'Sign-up' : 'Sign-in'} is not connected in this preview. No credentials were sent.` : `Could not ${register ? 'create your account' : 'sign in'}. Try again. Your password has been cleared.`)
    } finally {
      submitting.current = false
      if (active.current) { setPassword(''); setVisible(false); setBusy(false) }
    }
  }

  const state = failure || (route.account === 'session-expired' ? 'expired' : route.account === 'access-denied' ? 'forbidden' : null)
  const described = field => errors[field] ? `${field}-error` : undefined
  const form = <section className="auth-form" aria-labelledby="account-title">
    <h1 id="account-title">{register ? 'Sign up' : 'Sign in'}</h1>
    <p className="auth-lede">{register ? 'Create an account to get your API key.' : 'Sign in to see your traces.'}</p>
    <form noValidate onSubmit={submit} aria-busy={busy}>
      {register && <Field id="name" label="Name" error={errors.name}>
        <input ref={nameInput} id="name" autoComplete="name" required value={name} readOnly={busy} onChange={e => setName(e.target.value)} aria-invalid={!!errors.name} aria-describedby={described('name')}/>
      </Field>}
      <Field id="email" label="Email" error={errors.email}>
        <input ref={emailInput} id="email" type="email" autoComplete={register ? 'email' : 'username'} autoCapitalize="none" spellCheck={false} inputMode="email" placeholder="you@example.com" required value={email} readOnly={busy} onChange={e => setEmail(e.target.value)} aria-invalid={!!errors.email} aria-describedby={described('email')}/>
      </Field>
      <Field id="password" label="Password" error={errors.password} hint={register ? 'At least 8 characters.' : null}>
        <PasswordInput id="password" value={password} onChange={e => setPassword(e.target.value)} visible={visible} onToggle={() => setVisible(value => !value)} busy={busy} error={errors.password} hint={register ? 'At least 8 characters.' : null} inputRef={passwordInput} autocomplete={register ? 'new-password' : 'current-password'}/>
      </Field>
      {message && <p className="auth-alert" role="alert">{message}</p>}
      <button className="auth-submit" disabled={busy}>{busy ? register ? 'Creating account…' : 'Signing in…' : register ? 'Create account' : 'Sign in'}</button>
      <span className="sr-only" role="status">{busy ? register ? 'Submitting sign-up' : 'Submitting sign in' : ''}</span>
    </form>
    <p className="auth-switch">{register ? 'Already have an account?' : 'New to Agent Debugger?'} <a href={accountHref(register ? 'login' : 'register', target)}>{register ? 'Sign in' : 'Sign up'}</a></p>
  </section>

  return <div className="auth">
    <a className="skip-link" href="#account-content" onClick={event => { event.preventDefault(); main.current?.focus() }}>Skip to content</a>
    <header className="adbg-header"><div className="adbg-container adbg-header-inner"><Wordmark/><ThemeToggle/></div></header>
    <div className="auth-body">
      <main id="account-content" ref={main} tabIndex="-1" className="auth-main">
        <div className="auth-column">
          {state ? <AccessState kind={state} target={target}/> : issuedKey ? <ApiKeyReveal apiKey={issuedKey} onContinue={() => { window.location.hash = runsHref(DURABLE_PROJECT) }}/> : form}
          <a className="auth-back" href="#/"><Icon name="back"/>Back to home</a>
        </div>
      </main>
      <Showcase/>
    </div>
  </div>
}
