export default function Header({ pill, historyOpen, onToggleHistory }) {
  return (
    <header className="topbar">
      <div className="brand">
        <div className="brand-mark" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="22" height="22" fill="none"><path d="M12 2 3 7l9 5 9-5-9-5Z" fill="currentColor" opacity=".9"/><path d="m3 12 9 5 9-5M3 17l9 5 9-5" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round"/></svg>
        </div>
        <div>
          <p className="eyebrow">Hill travel, planned calmly</p>
          <h1>Sheikah Slate</h1>
        </div>
      </div>
      <div className="topbar-actions">
        <div id="live-pill" className="live-pill"><span className={`dot ${pill.tone}`}></span><span>{pill.text}</span></div>
        <button id="history-toggle" className="ghost-btn" type="button" aria-expanded={historyOpen} aria-controls="history-drawer" onClick={onToggleHistory}>Plan history</button>
      </div>
    </header>
  )
}
