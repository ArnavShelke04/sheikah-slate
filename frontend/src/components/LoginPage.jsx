import { useState } from 'react'
import { loginUser, registerUser } from '../lib/api'

export default function LoginPage({ onSignIn }) {
  const [mode, setMode] = useState('login') // 'login' | 'register'
  const [name, setName] = useState('')
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [submitting, setSubmitting] = useState(false)
  const [error, setError] = useState('')

  async function handleSubmit(e) {
    e.preventDefault()
    const cleanEmail = email.trim()
    if (!cleanEmail) {
      setError('Enter your email address to continue.')
      return
    }
    if (mode === 'register' && !name.trim()) {
      setError('Enter your full name to create an account.')
      return
    }
    if (!password) {
      setError('Enter your password.')
      return
    }
    if (mode === 'register' && password.length < 6) {
      setError('Password must be at least 6 characters.')
      return
    }

    setError('')
    setSubmitting(true)
    try {
      const auth =
        mode === 'register'
          ? await registerUser({ email: cleanEmail, name: name.trim(), password })
          : await loginUser({ email: cleanEmail, password })
      onSignIn(auth)
    } catch (err) {
      setError(err.message || 'Authentication failed.')
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <main className="auth-shell" aria-label="Sign in">
      <section className="auth-card">
        <div className="auth-brand">
          <div className="brand-mark" aria-hidden="true">
            <svg viewBox="0 0 24 24" width="22" height="22" fill="none">
              <path d="M12 2 3 7l9 5 9-5-9-5Z" fill="currentColor" opacity=".95" />
              <path d="m3 12 9 5 9-5M3 17l9 5 9-5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
            </svg>
          </div>
          <div>
            <p className="eyebrow">Sheikah Slate</p>
            <h1>{mode === 'register' ? 'Create your traveler account' : 'Sign in to plan your trip'}</h1>
          </div>
        </div>

        <p className="auth-lead">
          Weather- and hazard-aware itineraries for Uttarakhand &amp; Himachal Pradesh.
        </p>

        <div className="auth-tabs" role="tablist" aria-label="Account action">
          <button
            id="tab-signin"
            type="button"
            role="tab"
            aria-selected={mode === 'login'}
            className={`auth-tab ${mode === 'login' ? 'active' : ''}`}
            onClick={() => {
              setMode('login')
              setError('')
            }}
          >
            Sign in
          </button>
          <button
            id="tab-register"
            type="button"
            role="tab"
            aria-selected={mode === 'register'}
            className={`auth-tab ${mode === 'register' ? 'active' : ''}`}
            onClick={() => {
              setMode('register')
              setError('')
            }}
          >
            Create account
          </button>
        </div>

        <form id="login-form" className="auth-form" onSubmit={handleSubmit} noValidate>
          {mode === 'register' ? (
            <div>
              <label htmlFor="login-name">Full name</label>
              <input
                id="login-name"
                name="name"
                type="text"
                autoComplete="name"
                placeholder="Your Name"
                value={name}
                onChange={(e) => setName(e.target.value)}
                required
              />
            </div>
          ) : null}

          <div>
            <label htmlFor="login-email">Email</label>
            <input
              id="login-email"
              name="email"
              type="email"
              autoComplete="email"
              placeholder="traveler@example.com"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
            />
          </div>

          <div>
            <label htmlFor="login-password">Password</label>
            <input
              id="login-password"
              name="password"
              type="password"
              autoComplete={mode === 'register' ? 'new-password' : 'current-password'}
              placeholder={mode === 'register' ? 'At least 6 characters' : 'Enter password'}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              required
            />
          </div>

          {error ? (
            <p id="login-error" className="auth-error" role="alert">
              {error}
            </p>
          ) : null}

          <button id="login-submit" className="primary" type="submit" disabled={submitting}>
            <span>
              {submitting
                ? mode === 'register'
                  ? 'Creating account…'
                  : 'Signing in…'
                : mode === 'register'
                  ? 'Create account & continue'
                  : 'Sign in'}
            </span>
          </button>
        </form>
      </section>
    </main>
  )
}
