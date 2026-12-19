import TripForm from './TripForm'
import { fmtTime } from '../lib/time'

export default function HomePage({ user, savedTrips, onOpenSavedTrip, tripFormProps }) {
  return (
    <main className="home-shell" aria-label="Trip configuration home">
      <div className="home-intro">
        <p className="eyebrow">Welcome back{user?.name ? `, ${user.name}` : ''}</p>
        <h1>Plan a safe hill itinerary</h1>
        <p className="home-lead">
          Configure your base location, travel dates, and interests below. We evaluate weather,
          alerts, and road safety before generating your route on the map.
        </p>
      </div>

      <div className="home-card">
        <TripForm {...tripFormProps} />
      </div>

      {savedTrips && savedTrips.length > 0 ? (
        <section className="saved-trips-card" aria-label="Your saved itineraries">
          <div className="saved-trips-head">
            <div>
              <p className="section-kicker">Your trips</p>
              <h2>Recent saved itineraries</h2>
            </div>
          </div>
          <ul className="saved-trips-list">
            {savedTrips.slice(0, 5).map((item) => (
              <li key={item.id} className="saved-trip-row">
                <div>
                  <div className="saved-trip-title">
                    {`Trip #${item.id} · ${(item.stops || []).length} stop${(item.stops || []).length === 1 ? '' : 's'} (${item.pace} pace)`}
                  </div>
                  <div className="saved-trip-meta">
                    {`${fmtTime(item.start_ts)} → ${fmtTime(item.end_ts)} · (${Number(item.base_lat).toFixed(2)}, ${Number(item.base_lon).toFixed(2)})`}
                  </div>
                </div>
                <button
                  type="button"
                  className="ghost-btn"
                  onClick={() => onOpenSavedTrip(item)}
                >
                  Open on map
                </button>
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </main>
  )
}
