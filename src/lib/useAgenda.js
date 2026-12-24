import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { api } from './api'
import { findNextFree, horizonOf, isMonthLoaded, monthRange } from './slots'

/**
 * Carrega a agenda de todas as especialidades, um mês por consulta: o mês em
 * exibição e os que a busca pelo próximo horário livre ainda precisa ver.
 *
 * `target` são as especialidades da pré-seleção (as do card clicado, ou todas).
 */
export function useAgenda({ specialties, target, month, modality, todayIso, onError }) {
  const [agenda, setAgenda] = useState({})
  const [lastDate, setLastDate] = useState(null)
  // Consultas em andamento; trocado em `reload` para descartar as antigas.
  const inFlight = useRef(new Set())

  const horizon = horizonOf(lastDate, todayIso)
  const nextFree = useMemo(
    () => findNextFree(agenda, specialties, modality, todayIso, horizon),
    [agenda, specialties, modality, todayIso, horizon],
  )
  const targetFree = useMemo(
    () => findNextFree(agenda, target, modality, todayIso, horizon),
    [agenda, target, modality, todayIso, horizon],
  )

  const nextMonth = nextFree.month
  const targetMonth = targetFree.month
  useEffect(() => {
    const requests = inFlight.current
    new Set([month, nextMonth, targetMonth].filter(Boolean)).forEach((wanted) => {
      const { from, to } = monthRange(wanted, todayIso)
      specialties.forEach((s) => {
        const key = `${s.id}:${wanted}`
        if (agenda[wanted]?.[s.id] || requests.has(key)) return
        requests.add(key)
        api
          .get(`/api/slots?specialty_id=${s.id}&date_from=${from}&date_to=${to}`)
          .then((data) => {
            if (inFlight.current !== requests) return
            const days = Object.fromEntries(data.days.map((d) => [d.date, d.slots]))
            setLastDate(data.last_date)
            setAgenda((a) => ({ ...a, [wanted]: { ...a[wanted], [s.id]: days } }))
          })
          .catch(() => {
            if (inFlight.current === requests) onError()
          })
          .finally(() => requests.delete(key))
      })
    })
  }, [agenda, specialties, month, nextMonth, targetMonth, todayIso, onError])

  const reload = useCallback(() => {
    inFlight.current = new Set()
    setAgenda({})
  }, [])

  return {
    agenda,
    horizon,
    nextFree,
    targetFree,
    loadingMonth: specialties.length > 0 && !isMonthLoaded(agenda, month, specialties),
    reload,
  }
}
