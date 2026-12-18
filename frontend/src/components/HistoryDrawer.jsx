import { fmtTime } from '../lib/time'

export default function HistoryDrawer({ open, events, onClose }) {
  return (
    <aside id="history-drawer" className="panel history-drawer" aria-label="Plan history" hidden={!open}>
      <div className="drawer-head">
        <div>
          <p className="section-kicker">Changes</p>
          <h2>Why did my plan change?</h2>
        </div>
        <button id="history-close" className="ghost-btn" type="button" onClick={onClose}>Close</button>
      </div>
      <ol id="history-list" className="history-list">
        {events.map((event) => (
          <li key={event.id}>
            <div className="meta">{`${fmtTime(event.ts)} · ${event.trigger}`}</div>
            <div className="reason">{event.reason || 'Plan changed'}</div>
          </li>
        ))}
      </ol>
    </aside>
  )
}
