import { useState } from 'react'
import { adminApi } from '../../lib/adminSession'
import { DEFAULT_LOCATION } from '../../lib/appointmentLabels'
import { useForceable } from '../../lib/useForceable'
import { useResource } from '../../lib/useResource'
import { minToTime, timeToMin } from './utils'

const PERIODS = '/api/admin/availability/periods'
const RULES = '/api/admin/availability/rules'

async function loadSchedule() {
  const [periods, rules] = await Promise.all([adminApi.get(PERIODS), adminApi.get(RULES)])
  return { periods, rules }
}

// Only the structured 409 (confirmed appointments left outside the effective
// schedule) can be forced; overlapping rules are a plain error.
function askAboutOrphans({ payload }) {
  if (!payload || typeof payload !== 'object') return null
  return {
    title: 'Consultas fora do novo horário',
    message: `${payload.message} (${payload.appointments?.length ?? 0} consulta(s) afetada(s)). Salvar mesmo assim?`,
    confirmLabel: 'Salvar mesmo assim',
  }
}

// First free gap of the day from 08:00, up to 4h long, or null.
function freeRange(dayRules) {
  const taken = dayRules
    .map((r) => [timeToMin(r.start_time), timeToMin(r.end_time)])
    .sort((a, b) => a[0] - b[0])
  const lastMin = 23 * 60 + 30
  let start = 8 * 60
  for (const [s, e] of taken) {
    if (start + 60 <= s) return [start, Math.min(start + 240, s)]
    start = Math.max(start, e)
  }
  return start + 60 <= lastMin ? [start, Math.min(start + 240, lastMin)] : null
}

/**
 * A programação da clínica: vigências, suas regras semanais, os comandos que as
 * mudam e a confirmação quando a mudança deixaria consultas de fora
 * (`conflict`). Os comandos cuidam do próprio aviso de sucesso ou erro.
 */
export function useSchedule(showToast) {
  const { data, setData, failed, reload } = useResource(loadSchedule, { periods: [], rules: [] })
  const { periods, rules } = data
  // Vigência shown in the scheduler; survives closing and reopening it.
  const [selectedId, setSelectedId] = useState(null)
  const [running, setRunning] = useState(false)
  const conflict = useForceable()

  const setPeriods = (change) => setData((d) => ({ ...d, periods: change(d.periods) }))
  const setRules = (change) => setData((d) => ({ ...d, rules: change(d.rules) }))

  const run = async (command, fallback) => {
    setRunning(true)
    try {
      await command()
    } catch (err) {
      showToast(err.detail || (typeof fallback === 'function' ? fallback() : fallback), 'error')
    } finally {
      setRunning(false)
    }
  }

  const save = (send) => conflict.attempt(send, askAboutOrphans)

  // The server copies the rules of the vigência it overlaps into the new one.
  const createPeriod = (dates) =>
    run(async () => {
      const created = await save((force) => adminApi.post(PERIODS, { ...dates, force }))
      if (!created) return
      await reload()
      setSelectedId(created.id)
      showToast('Janela de horário criada.')
    }, 'Não foi possível criar a janela de horário.')

  const updatePeriod = (period, patch) =>
    run(async () => {
      const updated = await save((force) =>
        adminApi.patch(`${PERIODS}/${period.id}`, { ...patch, force }),
      )
      if (!updated) return
      setPeriods((list) => list.map((p) => (p.id === period.id ? updated : p)))
      showToast('Janela de horário atualizada.')
    }, 'Não foi possível atualizar a janela de horário.')

  const deletePeriod = (period) =>
    run(async () => {
      await adminApi.delete(`${PERIODS}/${period.id}`)
      setPeriods((list) => list.filter((p) => p.id !== period.id))
      setRules((list) => list.filter((r) => r.period_id !== period.id))
      setSelectedId(null)
      showToast('Janela de horário excluída.')
    }, 'Não foi possível excluir.')

  // New range on a day, with the local of the day's last range — tweak it
  // inline afterwards.
  const addRule = (periodId, weekday, dayRules) => {
    const range = freeRange(dayRules)
    if (!range) {
      showToast('Não há espaço livre nesse dia para outro horário.', 'error')
      return undefined
    }
    const model = dayRules.at(-1) || rules.filter((r) => r.period_id === periodId).at(-1)
    return run(async () => {
      const created = await adminApi.post(RULES, {
        period_id: periodId,
        weekday,
        start_time: minToTime(range[0]),
        end_time: minToTime(range[1]),
        location: model?.location || DEFAULT_LOCATION,
        also_online: model?.also_online || false,
        active: true,
      })
      setRules((list) => [...list, created])
    }, 'Não foi possível adicionar o horário.')
  }

  // Inline edit (times or local).
  const updateRule = (rule, patch) =>
    run(async () => {
      const updated = await save((force) =>
        adminApi.patch(`${RULES}/${rule.id}`, { ...patch, force }),
      )
      if (!updated) return
      setRules((list) => list.map((r) => (r.id === rule.id ? updated : r)))
      showToast('location' in patch ? 'Local atualizado.' : 'Horário atualizado.')
    }, 'Não foi possível atualizar a programação.')

  const deleteRule = (rule) =>
    run(async () => {
      await adminApi.delete(`${RULES}/${rule.id}`)
      setRules((list) => list.filter((r) => r.id !== rule.id))
      showToast('Programação excluída.')
    }, 'Não foi possível excluir.')

  // Copies each source rule (same vigência and local) onto the target
  // weekdays. Additive: rules that overlap an existing one on the target day
  // are rejected by the API and reported, never replaced.
  const copyRules = (sourceRules, weekdays) =>
    run(async () => {
      const total = sourceRules.length * weekdays.length
      let copied = 0
      for (const weekday of weekdays) {
        for (const r of sourceRules) {
          try {
            const created = await adminApi.post(RULES, {
              period_id: r.period_id,
              weekday,
              start_time: r.start_time,
              end_time: r.end_time,
              location: r.location,
              also_online: r.also_online,
              active: true,
            })
            copied += 1
            setRules((list) => [...list, created])
          } catch (err) {
            if (err.status !== 409) throw err
          }
        }
      }
      if (copied === total) {
        showToast(`${copied} horário(s) copiado(s).`)
      } else {
        showToast(
          `${copied} copiado(s), ${total - copied} ignorado(s) por conflito com horários existentes.`,
          copied ? 'ok' : 'error',
        )
      }
    }, 'Não foi possível copiar todos os horários.')

  const clearDay = (dayRules) => {
    let removed = 0
    return run(async () => {
      for (const r of dayRules) {
        await adminApi.delete(`${RULES}/${r.id}`)
        removed += 1
        setRules((list) => list.filter((x) => x.id !== r.id))
      }
      showToast('Dia desativado.')
    }, () => `Não foi possível remover tudo (${removed} de ${dayRules.length}).`)
  }

  return {
    periods,
    rules,
    failed,
    reload,
    selectedId,
    select: setSelectedId,
    // While a conflict question is open the scheduler waits for the answer.
    busy: running && !conflict.question,
    conflict,
    createPeriod,
    updatePeriod,
    deletePeriod,
    addRule,
    updateRule,
    deleteRule,
    copyRules,
    clearDay,
  }
}
