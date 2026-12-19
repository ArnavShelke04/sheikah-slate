import { useEffect, useRef, useState } from 'react'
import Header from './components/Header'
import LoginPage from './components/LoginPage'
import HomePage from './components/HomePage'
import ItineraryPage from './components/ItineraryPage'
import {
  createCustomPlace,
  createItinerary,
  createShareLink,
  fetchEvents,
  fetchItineraries,
  fetchItinerary,
  fetchMe,
  fetchSharedItinerary,
  logoutUser,
  searchGeocode,
  setAccessToken,
  setUnauthorizedHandler,
} from './lib/api'
import { isoLocal, todayOffset } from './lib/time'

const POLL_INTERVAL_MS = 10000
const STREAM_RETRY_MS = 30000
const SESSION_USER_KEY = 'sheikah_user'

function loadCachedUser() {
  try {
    const raw = sessionStorage.getItem(SESSION_USER_KEY)
    return raw ? JSON.parse(raw) : null
  } catch {
    return null
  }
}

function initialShareToken() {
  try {
    return new URLSearchParams(window.location.search).get('share') || ''
  } catch {
    return ''
  }
}

export default function App() {
  const [user, setUser] = useState(loadCachedUser)
  const [shareToken, setShareToken] = useState(initialShareToken)
  const [sharedError, setSharedError] = useState('')
  const [page, setPage] = useState(() => {
    if (initialShareToken()) return 'shared'
    return loadCachedUser() ? 'home' : 'login'
  })
  const [savedTrips, setSavedTrips] = useState([])

  const [base, setBase] = useState({ lat: 30.3165, lon: 78.0322, label: 'Dehradun' })
  const [hotelQuery, setHotelQuery] = useState('Dehradun')
  const [hotelResults, setHotelResults] = useState([])
  const [placeQuery, setPlaceQuery] = useState('')
  const [placeResults, setPlaceResults] = useState([])
  const [selectedPlaces, setSelectedPlaces] = useState([])
  const [startDate, setStartDate] = useState(todayOffset(1))
  const [endDate, setEndDate] = useState(todayOffset(3))
  const [transportMode, setTransportMode] = useState('car')
  const [interests, setInterests] = useState(new Set(['viewpoint']))
  const [pace, setPace] = useState('normal')
  const [dailyStart, setDailyStart] = useState('09:00')
  const [dailyEnd, setDailyEnd] = useState('19:00')
  const [maxDrive, setMaxDrive] = useState(480)
  const [pickMode, setPickMode] = useState('none')
  const [submitting, setSubmitting] = useState(false)
  const [mapDirty, setMapDirty] = useState(false)
  const [status, setStatus] = useState('')
  const [pill, setPill] = useState({ text: 'Ready', tone: '' })
  const [banner, setBanner] = useState({ text: '', danger: false, show: false })
  const [plan, setPlan] = useState(null)
  const [history, setHistory] = useState([])
  const [historyOpen, setHistoryOpen] = useState(false)
  const [highlights, setHighlights] = useState({ added: [], removed: [] })
  const [shareUrl, setShareUrl] = useState('')
  const [sharing, setSharing] = useState(false)
  const [shareCopied, setShareCopied] = useState(false)

  const eventSourceRef = useRef(null)
  const pollTimerRef = useRef(null)
  const retryTimerRef = useRef(null)
  const prevStopsRef = useRef(new Map())
  const removedStopsRef = useRef(new Map())
  const planRef = useRef(null)

  useEffect(() => {
    planRef.current = plan
  }, [plan])

  function clearSessionState() {
    closeStream()
    stopPolling()
    setAccessToken('')
    try {
      sessionStorage.removeItem(SESSION_USER_KEY)
    } catch {
      /* ignore */
    }
    setUser(null)
    setPlan(null)
    planRef.current = null
    setSavedTrips([])
    setHistory([])
    setHistoryOpen(false)
    setShareUrl('')
    setPage('login')
  }

  async function refreshSavedTrips() {
    try {
      const list = await fetchItineraries()
      if (Array.isArray(list)) setSavedTrips(list)
    } catch {
      /* ignore */
    }
  }

  useEffect(() => {
    let cancelled = false

    async function loadShared(token) {
      setSharedError('')
      setPill({ text: 'Loading shared trip…', tone: '' })
      try {
        const sharedPlan = await fetchSharedItinerary(token)
        if (cancelled) return
        setBase({
          lat: Number(sharedPlan.base_lat),
          lon: Number(sharedPlan.base_lon),
          label: `Shared trip #${sharedPlan.id}`,
        })
        applyPlan(sharedPlan, { clearHighlights: true })
        setPill({ text: `Shared · v${sharedPlan.version}`, tone: 'live' })
        setPage('shared')
      } catch (err) {
        if (cancelled) return
        setPlan(null)
        setSharedError(err.message || 'This shared itinerary link is invalid or unavailable.')
        setPill({ text: 'Link unavailable', tone: 'warn' })
        setPage('shared')
      }
    }

    if (shareToken) {
      loadShared(shareToken)
      return () => {
        cancelled = true
      }
    }

    setUnauthorizedHandler(() => {
      clearSessionState()
    })

    async function restoreAuth() {
      try {
        const me = await fetchMe()
        if (cancelled || !me) return
        try {
          sessionStorage.setItem(SESSION_USER_KEY, JSON.stringify(me))
        } catch {
          /* ignore */
        }
        setUser(me)
        setPage((prev) => (prev === 'login' ? 'home' : prev))
        await refreshSavedTrips()
      } catch {
        if (!cancelled) {
          clearSessionState()
        }
      }
    }
    restoreAuth()

    return () => {
      cancelled = true
      setUnauthorizedHandler(null)
      closeStream()
      stopPolling()
    }
  }, [shareToken])

  useEffect(() => {
    const t = setTimeout(async () => {
      if (!hotelQuery || hotelQuery.trim().length < 2 || hotelQuery.trim() === base.label) {
        setHotelResults([])
        return
      }
      try {
        setHotelResults((await searchGeocode(hotelQuery)).slice(0, 6))
      } catch {
        /* ignore transient geocode lookup error */
      }
    }, 250)
    return () => clearTimeout(t)
  }, [hotelQuery, base.label])

  useEffect(() => {
    const t = setTimeout(async () => {
      if (!placeQuery || placeQuery.trim().length < 2) {
        setPlaceResults([])
        return
      }
      try {
        setPlaceResults((await searchGeocode(placeQuery)).slice(0, 6))
      } catch {
        /* ignore transient geocode lookup error */
      }
    }, 250)
    return () => clearTimeout(t)
  }, [placeQuery])

  async function handleSignIn(authPayload) {
    const signedUser = authPayload?.user || authPayload
    if (authPayload?.access_token) {
      setAccessToken(authPayload.access_token)
    }
    try {
      sessionStorage.setItem(SESSION_USER_KEY, JSON.stringify(signedUser))
    } catch {
      /* ignore */
    }
    setUser(signedUser)
    setPage('home')
    await refreshSavedTrips()
  }

  async function handleSignOut() {
    await logoutUser()
    clearSessionState()
  }

  function exitSharedModeToLogin() {
    try {
      window.history.replaceState({}, '', window.location.pathname)
    } catch {
      /* ignore */
    }
    setShareToken('')
    setSharedError('')
    setPlan(null)
    setPage(user ? 'home' : 'login')
  }

  function addPlace(place) {
    const id = Number(place.id)
    setSelectedPlaces((prev) =>
      prev.some((p) => Number(p.id) === id)
        ? prev
        : [
            ...prev,
            {
              id,
              name: place.name,
              lat: Number(place.lat),
              lon: Number(place.lon),
              sourceLabel: place.sourceLabel || (place.source === 'user' ? 'Custom' : 'Place'),
            },
          ],
    )
  }

  function pickHotel(result) {
    const lat = Number(result.lat)
    const lon = Number(result.lon)
    setBase({ lat, lon, label: result.name })
    setHotelQuery(result.name)
    setHotelResults([])
  }

  function pickPreset(preset) {
    setBase({ lat: preset.lat, lon: preset.lon, label: preset.name })
    setHotelQuery(preset.name)
    setHotelResults([])
    setStatus('')
  }

  async function pickStop(result) {
    try {
      const place = await createCustomPlace(result.name, Number(result.lat), Number(result.lon))
      addPlace({ ...place, sourceLabel: 'Search' })
      setPlaceQuery('')
      setPlaceResults([])
      setStatus(`Added stop: ${place.name}`)
    } catch (err) {
      setStatus(`Could not add stop: ${err.message}`)
    }
  }

  function onMapPickHotel(lat, lon) {
    const label = `Pinned base (${lat.toFixed(4)}, ${lon.toFixed(4)})`
    setBase({ lat, lon, label })
    setHotelQuery(label)
    setMapDirty(true)
  }

  async function onMapPickStop(lat, lon) {
    try {
      const place = await createCustomPlace(`Map stop (${lat.toFixed(4)}, ${lon.toFixed(4)})`, lat, lon)
      addPlace({ ...place, sourceLabel: 'Map pin' })
      setMapDirty(true)
    } catch (err) {
      setBanner({ show: true, danger: true, text: `Could not add map stop: ${err.message}` })
    }
  }

  function toggleInterest(value) {
    setInterests((prev) => {
      const next = new Set(prev)
      next.has(value) ? next.delete(value) : next.add(value)
      return next
    })
  }

  function storeStops(p) {
    prevStopsRef.current = new Map((p.stops || []).map((s) => [Number(s.place_id), s]))
  }

  function applyPlan(p, opts = {}) {
    if (opts.clearHighlights) {
      removedStopsRef.current = new Map()
      setHighlights({ added: [], removed: [] })
    } else {
      const nextRemoved = new Map(removedStopsRef.current)
      ;(opts.removedIds || []).forEach((rawId) => {
        const pid = Number(rawId)
        const existing = prevStopsRef.current.get(pid)
        if (existing) nextRemoved.set(pid, existing)
      })
      removedStopsRef.current = nextRemoved
      if (opts.addedIds || opts.removedIds) {
        setHighlights((h) => ({
          added: opts.addedIds ? opts.addedIds.map(Number) : h.added,
          removed: opts.removedIds ? opts.removedIds.map(Number) : h.removed,
        }))
      }
    }
    setPlan(p)
    planRef.current = p
    storeStops(p)
  }

  async function loadHistory(id) {
    if (!id) return
    try {
      setHistory(((await fetchEvents(id)) || []).slice().reverse())
    } catch {
      /* ignore */
    }
  }

  function closeStream() {
    if (eventSourceRef.current) {
      try {
        eventSourceRef.current.close()
      } catch {
        /* ignore */
      }
      eventSourceRef.current = null
    }
  }

  function stopPolling() {
    if (pollTimerRef.current) {
      clearInterval(pollTimerRef.current)
      pollTimerRef.current = null
    }
    if (retryTimerRef.current) {
      clearTimeout(retryTimerRef.current)
      retryTimerRef.current = null
    }
  }

  async function pollOnce(id) {
    const current = planRef.current
    if (!current || current.id !== id) return
    try {
      const next = await fetchItinerary(id)
      if (next.version === current.version) return
      const before = prevStopsRef.current
      const after = new Map((next.stops || []).map((s) => [Number(s.place_id), s]))
      const added = []
      const removed = []
      after.forEach((_, pid) => {
        if (!before.has(pid)) added.push(pid)
      })
      before.forEach((_, pid) => {
        if (!after.has(pid)) removed.push(pid)
      })
      applyPlan(next, { addedIds: added, removedIds: removed })
      setBanner({ show: true, danger: false, text: `Plan updated to version ${next.version}` })
      setPill({ text: 'Updated', tone: 'live' })
      await loadHistory(id)
    } catch {
      /* ignore */
    }
  }

  function startPolling(id) {
    if (pollTimerRef.current) return
    pollOnce(id)
    pollTimerRef.current = setInterval(() => pollOnce(id), POLL_INTERVAL_MS)
    retryTimerRef.current = setTimeout(() => {
      if (planRef.current?.id === id) openStream(id)
    }, STREAM_RETRY_MS)
  }

  async function refreshFromEvent(id, addedIds, removedIds, reason, danger) {
    try {
      const next = await fetchItinerary(id)
      applyPlan(next, { addedIds, removedIds })
      setBanner({ show: true, danger, text: reason || 'Plan updated' })
      setPill({ text: danger ? 'Attention' : 'Updated', tone: danger ? 'warn' : 'live' })
      await loadHistory(id)
    } catch (err) {
      setBanner({ show: true, danger: true, text: `Could not refresh plan: ${err.message}` })
    }
  }

  function openStream(id) {
    closeStream()
    if (!window.EventSource) {
      startPolling(id)
      return
    }
    const source = new EventSource(`/itineraries/${id}/stream`)
    eventSourceRef.current = source
    source.onopen = () => {
      if (eventSourceRef.current !== source) return
      stopPolling()
      setPill({ text: 'Live updates on', tone: 'live' })
    }
    source.addEventListener('plan_updated', (e) => {
      if (eventSourceRef.current !== source) return
      try {
        const p = JSON.parse(e.data)
        refreshFromEvent(
          id,
          p.added_place_ids || [],
          p.removed_place_ids || [],
          p.reason || 'Plan updated',
          false,
        )
      } catch {
        /* ignore */
      }
    })
    source.addEventListener('risk_changed', (e) => {
      if (eventSourceRef.current !== source) return
      try {
        const p = JSON.parse(e.data)
        const tokens = []
        Object.values(p.reasons || {}).forEach((list) =>
          (list || []).forEach((r) => tokens.push(r)),
        )
        refreshFromEvent(
          id,
          [],
          [],
          tokens.length ? `Risk changed: ${tokens.join('; ')}` : 'Risk conditions changed; checking your plan.',
          false,
        )
      } catch {
        /* ignore */
      }
    })
    source.addEventListener('no_safe_plan', (e) => {
      if (eventSourceRef.current !== source) return
      try {
        const p = JSON.parse(e.data)
        refreshFromEvent(
          id,
          [],
          [],
          `No safe plan: hold position or shelter. ${p.reason || ''}`.trim(),
          true,
        )
      } catch {
        /* ignore */
      }
    })
    source.onerror = () => {
      if (eventSourceRef.current !== source) return
      closeStream()
      startPolling(id)
    }
  }

  async function resolveBaseForSubmit() {
    const query = hotelQuery.trim()
    if (!query || query === base.label) {
      return base
    }
    const results = await searchGeocode(query)
    if (!results.length) {
      throw new Error(`No matching location found for "${query}". Pick a result or preset.`)
    }
    const first = results[0]
    const resolved = { lat: Number(first.lat), lon: Number(first.lon), label: first.name }
    setBase(resolved)
    setHotelQuery(first.name)
    setHotelResults([])
    return resolved
  }

  async function runPlanRequest(resolvedBase) {
    const p = await createItinerary({
      base_lat: Number(resolvedBase.lat),
      base_lon: Number(resolvedBase.lon),
      start_ts: isoLocal(`${startDate}T${dailyStart}`),
      end_ts: isoLocal(`${endDate}T${dailyEnd}`),
      interests: Array.from(interests),
      pace,
      must_visit_ids: selectedPlaces.map((x) => Number(x.id)),
      max_daily_drive_seconds: Math.round(Number(maxDrive) * 60),
      daily_start: dailyStart,
      daily_end: dailyEnd,
      transport_mode: transportMode,
    })
    closeStream()
    stopPolling()
    setBanner({ show: false, danger: false, text: '' })
    applyPlan(p, { clearHighlights: true })
    setMapDirty(false)
    setShareUrl('')
    setShareCopied(false)
    setPill({ text: `Plan ready (${p.stops.length} stops)`, tone: 'live' })
    openStream(p.id)
    await loadHistory(p.id)
    await refreshSavedTrips()
    return p
  }

  async function submitTrip(e) {
    e.preventDefault()
    if (!startDate || !endDate) {
      setStatus('Pick a start and end date.')
      return
    }
    if (endDate < startDate) {
      setStatus('End date must be on or after start date.')
      return
    }
    setSubmitting(true)
    setStatus('Building your itinerary…')
    setPill({ text: 'Planning…', tone: 'live' })
    try {
      const resolvedBase = await resolveBaseForSubmit()
      const p = await runPlanRequest(resolvedBase)
      setStatus(`Plan ready · ${p.stops.length} stops`)
      setHistoryOpen(false)
      setPickMode('none')
      setPage('itinerary')
    } catch (err) {
      setStatus(`Could not plan trip: ${err.message}`)
      setPill({ text: 'Needs attention', tone: 'warn' })
    } finally {
      setSubmitting(false)
    }
  }

  async function openSavedTrip(saved) {
    setBase({
      lat: Number(saved.base_lat),
      lon: Number(saved.base_lon),
      label: `Saved trip #${saved.id}`,
    })
    closeStream()
    stopPolling()
    setBanner({ show: false, danger: false, text: '' })
    applyPlan(saved, { clearHighlights: true })
    setMapDirty(false)
    setShareUrl('')
    setShareCopied(false)
    setPill({ text: `Trip #${saved.id} (${(saved.stops || []).length} stops)`, tone: 'live' })
    openStream(saved.id)
    await loadHistory(saved.id)
    setPage('itinerary')
  }

  async function handleReplanFromMap() {
    setSubmitting(true)
    setPill({ text: 'Updating…', tone: 'live' })
    try {
      await runPlanRequest(base)
      setPickMode('none')
    } catch (err) {
      setBanner({ show: true, danger: true, text: `Could not update route: ${err.message}` })
      setPill({ text: 'Needs attention', tone: 'warn' })
    } finally {
      setSubmitting(false)
    }
  }

  async function handleGenerateShare() {
    if (!plan) return
    setSharing(true)
    setShareCopied(false)
    try {
      const resp = await createShareLink(plan.id)
      const fullUrl = `${window.location.origin}${resp.share_url}`
      setShareUrl(fullUrl)
    } catch (err) {
      setBanner({ show: true, danger: true, text: `Could not create share link: ${err.message}` })
    } finally {
      setSharing(false)
    }
  }

  async function handleCopyShare() {
    if (!shareUrl) return
    try {
      if (navigator?.clipboard?.writeText) {
        await navigator.clipboard.writeText(shareUrl)
      }
      setShareCopied(true)
    } catch {
      setShareCopied(false)
    }
  }

  return (
    <div className="app-shell">
      <Header
        user={user}
        page={page}
        pill={pill}
        hasPlan={Boolean(plan)}
        historyOpen={historyOpen}
        onGoHome={() => {
          setPickMode('none')
          setHistoryOpen(false)
          setPage('home')
        }}
        onGoItinerary={() => {
          if (plan) setPage('itinerary')
        }}
        onToggleHistory={() => {
          const next = !historyOpen
          setHistoryOpen(next)
          if (next && plan) loadHistory(plan.id)
        }}
        onSignOut={handleSignOut}
      />

      {page === 'shared' ? (
        sharedError ? (
          <main className="auth-shell" aria-label="Shared itinerary error">
            <section id="shared-error" className="auth-card">
              <p className="eyebrow">Shared itinerary</p>
              <h1>Link not found</h1>
              <p className="auth-lead">{sharedError}</p>
              <button
                id="shared-back-login"
                type="button"
                className="primary"
                onClick={exitSharedModeToLogin}
              >
                <span>Go to Sheikah Slate</span>
              </button>
            </section>
          </main>
        ) : (
          <ItineraryPage
            base={base}
            selectedPlaces={[]}
            plan={plan}
            banner={{ text: '', danger: false, show: false }}
            highlights={{ added: [], removed: [] }}
            prevStops={new Map()}
            pickMode="none"
            setPickMode={() => {}}
            onMapPickHotel={() => {}}
            onMapPickStop={() => {}}
            onReplanFromMap={() => {}}
            replanning={false}
            mapDirty={false}
            historyOpen={false}
            history={[]}
            onCloseHistory={() => {}}
            onBackHome={exitSharedModeToLogin}
            readOnly={true}
            onSignInFromShare={exitSharedModeToLogin}
          />
        )
      ) : page === 'login' ? (
        <LoginPage onSignIn={handleSignIn} />
      ) : page === 'home' ? (
        <HomePage
          user={user}
          savedTrips={savedTrips}
          onOpenSavedTrip={openSavedTrip}
          tripFormProps={{
            base,
            hotelQuery,
            setHotelQuery,
            hotelResults,
            onPickHotel: pickHotel,
            onPickPreset: pickPreset,
            startDate,
            setStartDate,
            endDate,
            setEndDate,
            transportMode,
            setTransportMode,
            placeQuery,
            setPlaceQuery,
            placeResults,
            onPickStop: pickStop,
            selectedPlaces,
            onRemovePlace: (id) => setSelectedPlaces((prev) => prev.filter((p) => p.id !== id)),
            interests,
            onToggleInterest: toggleInterest,
            dailyStart,
            setDailyStart,
            dailyEnd,
            setDailyEnd,
            pace,
            setPace,
            maxDrive,
            setMaxDrive,
            onSubmit: submitTrip,
            submitting,
            status,
          }}
        />
      ) : (
        <ItineraryPage
          base={base}
          selectedPlaces={selectedPlaces}
          plan={plan}
          banner={banner}
          highlights={highlights}
          prevStops={removedStopsRef.current}
          pickMode={pickMode}
          setPickMode={setPickMode}
          onMapPickHotel={onMapPickHotel}
          onMapPickStop={onMapPickStop}
          onReplanFromMap={handleReplanFromMap}
          replanning={submitting}
          mapDirty={mapDirty}
          historyOpen={historyOpen}
          history={history}
          onCloseHistory={() => setHistoryOpen(false)}
          onBackHome={() => {
            setPickMode('none')
            setHistoryOpen(false)
            setPage('home')
          }}
          shareUrl={shareUrl}
          sharing={sharing}
          shareCopied={shareCopied}
          onGenerateShare={handleGenerateShare}
          onCopyShare={handleCopyShare}
        />
      )}

      <footer>
        Map data © OpenStreetMap contributors (ODbL) ·{' '}
        <a href="https://open-meteo.com/" target="_blank" rel="noopener">
          Weather data by Open-Meteo.com
        </a>{' '}
        · Alerts mirrored from NDMA SACHET; not an official warning channel.
        <br />
        Risk estimates are advisory and not a road-closure status.
      </footer>
    </div>
  )
}
