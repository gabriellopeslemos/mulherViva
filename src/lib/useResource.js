import { useCallback, useEffect, useRef, useState } from 'react'

/**
 * Dados carregados do servidor, com a própria falha: o sucesso de um recurso
 * nunca esconde o erro de outro. Recarrega quando `load` muda (memorize-o) ou
 * por `reload()`; só a resposta do pedido mais recente vale.
 */
export function useResource(load, initial) {
  const [data, setData] = useState(initial)
  const [failed, setFailed] = useState(false)
  const latest = useRef(null)

  const reload = useCallback(() => {
    const request = {}
    latest.current = request
    return load().then(
      (next) => {
        if (latest.current !== request) return
        setData(next)
        setFailed(false)
      },
      () => {
        if (latest.current === request) setFailed(true)
      },
    )
  }, [load])

  useEffect(() => {
    reload()
    return () => {
      latest.current = null
    }
  }, [reload])

  return { data, setData, failed, reload }
}
