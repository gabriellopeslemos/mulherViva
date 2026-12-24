// Sessão administrativa: única dona do token, da expiração e das chamadas
// autenticadas. Um 401 em qualquer chamada de `adminApi` encerra a sessão, e o
// App volta ao login — as telas do painel não precisam tratar 401.
import { useSyncExternalStore } from 'react'
import { api } from './api'

const TOKEN_KEY = 'mv_admin_token'

const listeners = new Set()

function getToken() {
  return localStorage.getItem(TOKEN_KEY)
}

function subscribe(listener) {
  listeners.add(listener)
  // Entrar ou sair em outra aba também vale para esta.
  window.addEventListener('storage', listener)
  return () => {
    listeners.delete(listener)
    window.removeEventListener('storage', listener)
  }
}

function start({ access_token: token }) {
  localStorage.setItem(TOKEN_KEY, token)
  listeners.forEach((notify) => notify())
}

function expire(token) {
  // Resposta atrasada de uma sessão anterior não derruba a atual.
  if (getToken() !== token) return
  localStorage.removeItem(TOKEN_KEY)
  listeners.forEach((notify) => notify())
}

export async function loginWithGoogle(credential) {
  start(await api.post('/api/auth/google', { credential }))
}

export async function loginForDev() {
  start(await api.post('/api/auth/dev-login'))
}

/** Há uma sessão aberta? (Se o token ainda vale, só o servidor sabe.) */
export function useAdminSession() {
  return useSyncExternalStore(subscribe, () => Boolean(getToken()))
}

async function authenticated(send) {
  const token = getToken()
  try {
    return await send({ token })
  } catch (err) {
    if (err.status === 401) expire(token)
    throw err
  }
}

/** Mesma interface de `api`, com o token da sessão. */
export const adminApi = {
  get: (path) => authenticated((opts) => api.get(path, opts)),
  post: (path, body) => authenticated((opts) => api.post(path, body, opts)),
  patch: (path, body) => authenticated((opts) => api.patch(path, body, opts)),
  delete: (path) => authenticated((opts) => api.delete(path, opts)),
  upload: (path, formData) => authenticated((opts) => api.upload(path, formData, opts)),
}
