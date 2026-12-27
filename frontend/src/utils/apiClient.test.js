import test from 'node:test'
import assert from 'node:assert/strict'
import { applicationFetch, fetchPages, isExpectedAbort } from './apiClient.js'

const browser = () => ({
  location: new URL('https://app.invalid/team'),
  localStorage: { getItem: key => key === 'ctl_token' ? 'synthetic' : null },
  trulinWorkspaceId: 'a'
})

test('only same-origin API calls receive credentials and workspace headers', async () => {
  const send = applicationFetch(async (_, init) => ({ ...init, status: 200 }), browser())
  for (const path of ['//remote.invalid/v1/users', '/other', 'https://app.invalid.remote.invalid/v1/users']) {
    assert.equal((await send(path)).headers, undefined)
  }
  const result = await send(new Request('https://app.invalid/v1/audit/export'))
  assert.equal(result.headers.get('Authorization'), 'Bearer synthetic')
  assert.equal(result.headers.get('X-Workspace-Id'), 'a')
  assert.equal(result.redirect, 'error')
})

test('workspace changes invalidate pending responses', async () => {
  const tab = browser()
  const send = applicationFetch(async () => {
    tab.trulinWorkspaceId = 'b'
    return new Response('private')
  }, tab)
  await assert.rejects(send('/v1/users/activity'), { name: 'AbortError' })
})

test('pagination follows offsets, retains filters and rejects incomplete collections', async () => {
  const pages = [{ id: 1 }, { id: 2 }, { id: 3 }]
  const path = '/v1/claims?limit=2&status=verified'
  const rows = await fetchPages(path, {}, async url => {
    const params = new URL(url, 'https://app.invalid').searchParams
    assert.equal(params.get('status'), 'verified')
    const offset = Number(params.get('offset'))
    return Response.json(pages.slice(offset, offset + 2))
  })
  assert.deepEqual(rows, pages)
  await assert.rejects(fetchPages(path, {}, async () => Response.json(pages)), /advance/)
  await assert.rejects(fetchPages(path, {}, async () => new Response(null, { status: 403 })), /403/)
})

test('isExpectedAbort ignores AbortError and unload cancellations only', () => {
  assert.equal(isExpectedAbort(new DOMException('cancelled', 'AbortError'), { __trulinUnloading: false }), true)
  assert.equal(isExpectedAbort(new TypeError('Load failed'), { __trulinUnloading: true }), true)
  assert.equal(isExpectedAbort(new TypeError('Load failed'), { __trulinUnloading: false }), false)
  assert.equal(isExpectedAbort(new Error('500 internal error'), { __trulinUnloading: false }), false)
})

test('transition token-rotation exemption is strictly pinned to POST switch and accept-direct', async () => {
  const mkTab = () => {
    let tok = 'tok-a'
    return {
      location: new URL('https://app.invalid/home'),
      localStorage: { getItem: key => key === 'ctl_token' ? tok : null },
      trulinWorkspaceId: 'ws-a',
      rotate: next => { tok = next }
    }
  }

  // POST /switch and POST /accept-direct MUST return the committed response despite token rotation.
  for (const path of ['/v1/organizations/org-b/switch', '/v1/organizations/invites/inv-1/accept-direct']) {
    const tab = mkTab()
    const send = applicationFetch(async () => {
      tab.rotate('tok-b')
      return new Response(JSON.stringify({ ok: true }), { status: 200 })
    }, tab)
    const res = await send(path, { method: 'POST' })
    assert.equal(res.status, 200)
  }

  // GET on those same pathnames (and POST on any other path) MUST still abort on token rotation.
  for (const [path, method] of [
    ['/v1/organizations/org-b/switch', 'GET'],
    ['/v1/organizations/invites/inv-1/accept-direct', 'GET'],
    ['/v1/organizations/org-b/settings', 'POST'],
  ]) {
    const tab = mkTab()
    const send = applicationFetch(async () => {
      tab.rotate('tok-b')
      return new Response(JSON.stringify({ secret: true }), { status: 200 })
    }, tab)
    await assert.rejects(send(path, { method }), { name: 'AbortError' })
  }
})
