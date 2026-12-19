const TOKEN_KEY = 'sheikah_access_token'
let onUnauthorizedHandler = null

export function setUnauthorizedHandler(fn) {
  onUnauthorizedHandler = typeof fn === 'function' ? fn : null
}

export function getAccessToken() {
  try {
    return sessionStorage.getItem(TOKEN_KEY) || ''
  } catch {
    return ''
  }
}

export function setAccessToken(token) {
  try {
    if (token) sessionStorage.setItem(TOKEN_KEY, token)
    else sessionStorage.removeItem(TOKEN_KEY)
  } catch {
    /* ignore storage error */
  }
}

function authHeaders(extra = {}) {
  const token = getAccessToken()
  return token ? { ...extra, Authorization: `Bearer ${token}` } : { ...extra }
}

export async function parseJson(response, { notifyUnauthorized = true } = {}) {
  if (!response.ok) {
    if (response.status === 401 && notifyUnauthorized && onUnauthorizedHandler) {
      onUnauthorizedHandler()
    }
    const body = await response.json().catch(() => ({ detail: response.statusText }))
    let detail = response.statusText
    if (body?.detail) {
      if (typeof body.detail === 'string') {
        detail = body.detail
      } else if (Array.isArray(body.detail)) {
        detail = body.detail.map((d) => d?.msg || JSON.stringify(d)).join('; ')
      } else {
        detail = JSON.stringify(body.detail)
      }
    }
    throw new Error(detail)
  }
  return response.json()
}

export const getJson = async (url, opts = {}) =>
  parseJson(
    await fetch(url, {
      credentials: 'include',
      headers: authHeaders(),
    }),
    opts,
  )

export const postJson = async (url, body, opts = {}) =>
  parseJson(
    await fetch(url, {
      method: 'POST',
      credentials: 'include',
      headers: authHeaders({ 'Content-Type': 'application/json' }),
      body: JSON.stringify(body),
    }),
    opts,
  )

export const registerUser = (payload) =>
  postJson('/auth/register', payload, { notifyUnauthorized: false })

export const loginUser = (payload) =>
  postJson('/auth/login', payload, { notifyUnauthorized: false })

export const logoutUser = () =>
  postJson('/auth/logout', {}, { notifyUnauthorized: false }).catch(() => ({ status: 'ok' }))

export const fetchMe = () => getJson('/auth/me', { notifyUnauthorized: false })

export const searchGeocode = async (q) => {
  const doc = await getJson(`/geocode?q=${encodeURIComponent(q.trim())}`)
  return Array.isArray(doc) ? doc : doc.results || []
}

export const createCustomPlace = (name, lat, lon) =>
  postJson('/places/custom', { name, lat, lon, category: 'attraction', visit_minutes: 60 })

export const createItinerary = (payload) => postJson('/itineraries', payload)
export const fetchItineraries = () => getJson('/itineraries')
export const fetchItinerary = (id) => getJson(`/itineraries/${id}`)
export const fetchEvents = (id) => getJson(`/itineraries/${id}/events`)
export const createShareLink = (id) => postJson(`/itineraries/${id}/share`, {})
export const fetchSharedItinerary = (token) =>
  getJson(`/itineraries/shared/${encodeURIComponent(token)}`, { notifyUnauthorized: false })
