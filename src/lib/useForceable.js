import { useCallback, useRef, useState } from 'react'

/**
 * Fluxo dos conflitos do painel: tentar, perguntar, repetir com `force`.
 *
 * `attempt(send, ask)` chama `send(false)`. Num 409, `ask(err)` devolve a
 * pergunta a mostrar (ou null, se o erro não é contornável); ela fica em
 * `question` até `accept()`, que chama `send(true)`, ou `dismiss()`. Resolve com
 * a resposta do servidor, ou com undefined se a pessoa desistiu; os demais
 * erros são lançados.
 */
export function useForceable() {
  const [question, setQuestion] = useState(null)
  const [sending, setSending] = useState(false)
  const answer = useRef(null)

  const settle = useCallback((accepted) => {
    answer.current?.(accepted)
    answer.current = null
  }, [])

  const accept = useCallback(() => settle(true), [settle])

  const dismiss = useCallback(() => {
    settle(false)
    setQuestion(null)
  }, [settle])

  const attempt = useCallback(
    async (send, ask) => {
      const run = async (force) => {
        setSending(true)
        try {
          return await send(force)
        } finally {
          setSending(false)
        }
      }

      dismiss()
      try {
        return await run(false)
      } catch (err) {
        const asked = err.status === 409 ? ask(err) : null
        if (!asked) throw err
        const accepted = await new Promise((resolve) => {
          answer.current = resolve
          setQuestion(asked)
        })
        if (!accepted) return undefined
        try {
          return await run(true)
        } finally {
          setQuestion((current) => (current === asked ? null : current))
        }
      }
    },
    [dismiss],
  )

  return { attempt, question, sending, accept, dismiss }
}
