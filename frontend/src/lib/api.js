export async function parseJson(response) {
  if (!response.ok) {
    const body = await response.json().catch(() => ({ detail: response.statusText }))
    const detail = body?.detail ? JSON.stringify(body.detail) : response.statusText
    throw new Error(detail)
  }
  return response.json()
}

export const getJson = async (url) => parseJson(await fetch(url))

export const postJson = async (url, body) =>
  parseJson(await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }))

export const searchGeocode = async (q) => {
  const doc = await getJson(`/geocode?q=${encodeURIComponent(q.trim())}`)
  return Array.isArray(doc) ? doc : (doc.results || [])
}

export const createCustomPlace = (name, lat, lon) =>
  postJson('/places/custom', { name, lat, lon, category: 'attraction', visit_minutes: 60 })

export const createItinerary = (payload) => postJson('/itineraries', payload)
export const fetchItinerary = (id) => getJson(`/itineraries/${id}`)
export const fetchEvents = (id) => getJson(`/itineraries/${id}/events`)
