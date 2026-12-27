const scoped = /^\/v1\/(?:documents|folders|document-batches|claims|conflicts|lineage|review|sources|audit|decisions|hitl|monitoring|steward|users|webhooks|red-team|merkle|mcp)(?:\/|$)/

export function isExpectedAbort(err, browser = (typeof window !== 'undefined' ? window : undefined)) {
  if (!err) return false
  if (err.name === 'AbortError') return true
  if (browser && browser.__trulinUnloading) return true
  return false
}

export function applicationFetch(send, browser) {
  return async (input, init = {}) => {
    const request = input instanceof Request ? input : undefined
    const url = new URL(request?.url ?? input, browser.location.href)
    if (url.origin !== browser.location.origin || !url.pathname.startsWith('/v1/')) {
      return send(input, init)
    }

    const headers = new Headers(init.headers ?? request?.headers)
    const storage = browser.localStorage
    const token = storage.getItem('ctl_token')
    const workspace = browser.trulinWorkspaceId
    if (token && !headers.has('Authorization')) headers.set('Authorization', 'Bearer ' + token)
    if (!headers.has('X-Device-Id')) headers.set('X-Device-Id', storage.getItem('ctl_device_id') || 'dev_client')
    const bound = scoped.test(url.pathname) && !url.searchParams.has('workspace_id')
    if (bound && workspace && !headers.has('X-Workspace-Id')) headers.set('X-Workspace-Id', workspace)

    const response = await send(input, { ...init, headers, redirect: 'error' })
    const method = String(init.method ?? request?.method ?? 'GET').toUpperCase()
    const isOrgTransition =
      method === 'POST' &&
      /^\/v1\/organizations\/(?:[^/]+\/switch|invites\/[^/]+\/accept-direct)$/.test(url.pathname)
    if (!isOrgTransition && ((bound && workspace !== browser.trulinWorkspaceId) || token !== storage.getItem('ctl_token'))) {
      throw new DOMException('Session or workspace changed', 'AbortError')
    }
    if (response.status === 401 && token && headers.get('Authorization') === 'Bearer ' + token) {
      const error = await response.clone().json().catch(() => null)
      if (error?.detail?.includes?.('SESSION_SUPERSEDED') && storage.getItem('ctl_token') === token) {
        storage.removeItem('ctl_token')
        if (browser.BroadcastChannel) {
          const channel = new browser.BroadcastChannel('ctl_sync_channel')
          channel.postMessage({ type: 'SESSION_SUPERSEDED' })
          channel.close()
        }
      }
    }
    return response
  }
}

export async function fetchPages(path, options, send = fetch) {
  const [base, query] = path.split('?')
  const params = new URLSearchParams(query)
  const limit = Number(params.get('limit'))
  if (!Number.isInteger(limit) || limit < 1) throw new Error('Missing page size')
  const rows = new Map()
  for (let offset = 0; ; offset += limit) {
    params.set('offset', offset)
    const response = await send(base + '?' + params, options)
    if (!response.ok) throw new Error('Collection unavailable (' + response.status + ')')
    const page = await response.json()
    if (!Array.isArray(page)) throw new Error('Invalid collection')
    const before = rows.size
    for (const row of page) {
      if (!row.id) throw new Error('Missing collection identifier')
      rows.set(row.id, row)
    }
    if (page.length < limit) return [...rows.values()]
    if (before === rows.size) throw new Error('Pagination did not advance')
  }
}
