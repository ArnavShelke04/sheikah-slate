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

async function requestJson(url, { method = 'GET', body, opts = {} } = {}) {
  const headers = authHeaders(
    body !== undefined ? { 'Content-Type': 'application/json' } : {},
  )
  const response = await fetch(url, {
    method,
    credentials: 'include',
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  return parseJson(response, opts)
}

export const getJson = async (url, opts = {}) => requestJson(url, { opts })

export const postJson = async (url, body, opts = {}) =>
  requestJson(url, { method: 'POST', body: body === undefined ? {} : body, opts })

export const putJson = async (url, body, opts = {}) =>
  requestJson(url, { method: 'PUT', body, opts })

export const deleteJson = async (url, opts = {}) =>
  requestJson(url, { method: 'DELETE', opts })

function queryString(params) {
  const search = new URLSearchParams()
  Object.entries(params || {}).forEach(([key, value]) => {
    if (value !== undefined && value !== null && String(value).trim() !== '') {
      search.set(key, String(value))
    }
  })
  const text = search.toString()
  return text ? `?${text}` : ''
}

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
export const postProgress = (id, payload) => postJson(`/itineraries/${id}/progress`, payload)
export const replanItinerary = (id) => postJson(`/itineraries/${id}/replan`, {})

export const fetchEateries = (params = {}) => getJson(`/eateries${queryString(params)}`)
export const changeMeal = (id, dayIndex, payload) =>
  putJson(`/itineraries/${id}/meals/${dayIndex}`, payload)

export const fetchShare = (id) =>
  getJson(`/itineraries/${id}/share`, { notifyUnauthorized: false })
export const createShare = (id, regenerate = false) =>
  postJson(`/itineraries/${id}/share`, { regenerate })
export const revokeShare = (id) => deleteJson(`/itineraries/${id}/share`)

export const fetchShared = (token) =>
  getJson(`/shared/${encodeURIComponent(token)}`, { notifyUnauthorized: false })
export const fetchSharedEvents = (token) =>
  getJson(`/shared/${encodeURIComponent(token)}/events`, { notifyUnauthorized: false })
export const sharedStreamUrl = (token) =>
  `/shared/${encodeURIComponent(token)}/stream`
