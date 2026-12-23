import { useCallback, useEffect, useState } from 'react'

const TOAST_MS = 3500

/** Um aviso por vez; cada um fica `TOAST_MS` na tela, contados do próprio início. */
export function useToast() {
  const [toast, setToast] = useState(null)

  useEffect(() => {
    if (!toast) return undefined
    const timer = window.setTimeout(() => setToast(null), TOAST_MS)
    return () => window.clearTimeout(timer)
  }, [toast])

  const showToast = useCallback((message, kind = 'ok') => setToast({ message, kind }), [])

  return [toast, showToast]
}
