import { useState } from 'react'
import { createShare, revokeShare } from '../lib/api'

export default function SharePanel({ user, plan, readOnly }) {
  const [open, setOpen] = useState(false)
  const [link, setLink] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [busy, setBusy] = useState(false)
  const [copied, setCopied] = useState(false)

  if (readOnly || !plan?.id) return null

  async function openShare() {
    setOpen(true)
    setError('')
    setNotice('')
    if (!user) {
      setLink('')
      setError('Sign in and plan again to share this trip. Trips created while signed out cannot be shared.')
      return
    }
    setBusy(true)
    try {
      const share = await createShare(plan.id)
      setLink(`${window.location.origin}${share.path}`)
    } catch (err) {
      setLink('')
      setError(err.message || 'Could not create share link')
    } finally {
      setBusy(false)
    }
  }

  async function copyLink() {
    try {
      await navigator.clipboard.writeText(link)
      setCopied(true)
    } catch {
      setError('Copy failed. Select the link and copy it manually.')
    }
  }

  async function revoke() {
    setBusy(true)
    setError('')
    try {
      await revokeShare(plan.id)
      setLink('')
      setCopied(false)
      setNotice('Share link revoked. The old link no longer works.')
    } catch (err) {
      setError(err.message || 'Could not revoke share link')
    } finally {
      setBusy(false)
    }
  }

  return (
    <section className="share-panel" aria-label="Share itinerary">
      <div className="share-bar">
        <div>
          <p className="section-kicker">Share</p>
          <p className="share-lead">Send a read-only live copy of this trip.</p>
        </div>
        <button id="share-btn" type="button" className="ghost-btn" onClick={openShare} disabled={busy}>
          {busy ? 'Working…' : 'Share'}
        </button>
      </div>

      {open ? (
        <div className="share-body">
          {link ? (
            <>
              <label htmlFor="share-link">Read-only link</label>
              <div className="share-link-row">
                <input id="share-link" type="text" value={link} readOnly onFocus={(e) => e.target.select()} />
                <button type="button" className="mini-btn active" onClick={copyLink}>
                  {copied ? 'Copied' : 'Copy'}
                </button>
                <button type="button" className="mini-btn danger" onClick={revoke} disabled={busy}>
                  Revoke
                </button>
              </div>
              <p className="hint">
                Anyone with this link can view the live plan, but cannot edit it.
              </p>
            </>
          ) : null}
          {notice ? <p className="share-notice">{notice}</p> : null}
          {error ? (
            <p className="meal-error" role="alert">
              {error}
            </p>
          ) : null}
          <button type="button" className="text-btn" onClick={() => setOpen(false)}>
            Close
          </button>
        </div>
      ) : null}
    </section>
  )
}
