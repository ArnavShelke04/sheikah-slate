export default function Header({
  user,
  page,
  pill,
  hasPlan,
  historyOpen,
  onGoHome,
  onGoItinerary,
  onToggleHistory,
  onSignOut,
}) {
  return (
    <header className="topbar">
      <div className="brand">
        <div className="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="22" height="22" fill="none">
            <path d="M12 2 3 7l9 5 9-5-9-5Z" fill="currentColor" opacity=".95" />
            <path d="m3 12 9 5 9-5M3 17l9 5 9-5" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" />
          </svg>
        </div>
        <div>
          <p className="eyebrow">Hill travel, planned calmly</p>
          <h1>Sheikah Slate</h1>
        </div>
      </div>

      <nav className="topbar-actions" aria-label="Primary navigation">
        <div id="live-pill" className="live-pill">
          <span className={`dot ${pill.tone}`}></span>
          <span>{pill.text}</span>
        </div>

        {page === 'itinerary' ? (
          <button id="back-home-btn" className="ghost-btn" type="button" onClick={onGoHome}>
            ← Back to Home
          </button>
        ) : null}

        {page === 'home' && hasPlan ? (
          <button id="view-current-plan-btn" className="ghost-btn" type="button" onClick={onGoItinerary}>
            View last trip →
          </button>
        ) : null}

        {page === 'itinerary' ? (
          <button
            id="history-toggle"
            className="ghost-btn"
            type="button"
            aria-expanded={historyOpen}
            aria-controls="history-drawer"
            onClick={onToggleHistory}
          >
            Plan history
          </button>
        ) : null}

        {page === 'shared' ? (
          <span id="shared-readonly-badge" className="user-chip">View-only shared trip</span>
        ) : null}

        {user && page !== 'shared' ? (
          <div className="user-menu">
            <span className="user-chip" title={user.email}>{user.name}</span>
            <button id="sign-out-btn" className="ghost-btn" type="button" onClick={onSignOut}>
              Sign out
            </button>
          </div>
        ) : null}
      </nav>
    </header>
  )
}
