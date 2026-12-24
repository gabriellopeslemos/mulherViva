// Regras de escolha de horário pela paciente, usadas pelo agendamento da
// landing page e pela autogestão. Só funções puras: datas são strings
// 'YYYY-MM-DD' e meses, 'YYYY-MM', então comparam e ordenam como texto.

// O backend corta consultas de horários maiores que isso (MAX_RANGE_DAYS).
export const MAX_RANGE_DAYS = 31

// Teto quando o backend não informa a última data (antecedência sem limite).
const MAX_ADVANCE_DAYS = 365

// ---- datas ----

export function toIsoDate(date) {
  const y = date.getFullYear()
  const m = String(date.getMonth() + 1).padStart(2, '0')
  const d = String(date.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

export function parseIsoDate(iso) {
  const [y, m, d] = iso.split('-').map(Number)
  return new Date(y, m - 1, d)
}

export function addDays(iso, n) {
  const date = parseIsoDate(iso)
  date.setDate(date.getDate() + n)
  return toIsoDate(date)
}

export function daysBetween(from, to) {
  return Math.round((parseIsoDate(to) - parseIsoDate(from)) / 86_400_000)
}

export const monthOf = (iso) => iso.slice(0, 7)

export function addMonths(month, n) {
  const [y, m] = month.split('-').map(Number)
  return monthOf(toIsoDate(new Date(y, m - 1 + n, 1)))
}

/** Dias do mês ainda agendáveis: do dia 1 (ou de hoje) ao último do mês. */
export function monthRange(month, todayIso) {
  const first = `${month}-01`
  const last = addDays(`${addMonths(month, 1)}-01`, -1)
  return { from: first < todayIso ? todayIso : first, to: last }
}

// ---- horizonte ----

/** Última data agendável, a partir do `last_date` que acompanha os horários. */
export const horizonOf = (lastDate, todayIso) => lastDate ?? addDays(todayIso, MAX_ADVANCE_DAYS)

// ---- horários ----

// O mesmo início pode existir em mais de um local (regra `also_online`).
export const slotKey = (slot) => `${slot.start}-${slot.location}`

export const isSameSlot = (a, b) => Boolean(a && b) && slotKey(a) === slotKey(b)

export const slotsOfModality = (slots, modality) =>
  (slots ?? []).filter((slot) => slot.location === modality)

// ---- agenda: { [mês]: { [id da especialidade]: { [data]: horários } } } ----

export const isMonthLoaded = (agenda, month, specialties) =>
  specialties.every((s) => agenda[month]?.[s.id])

export const slotsOn = (agenda, specialtyId, iso, modality) =>
  slotsOfModality(agenda[monthOf(iso)]?.[specialtyId]?.[iso], modality)

/** Especialidades com algum horário no dia. */
export const specialtiesOnDate = (agenda, specialties, iso, modality) =>
  specialties.filter((s) => slotsOn(agenda, s.id, iso, modality).length > 0)

/**
 * Especialidades que oferecem exatamente este horário. A grade varia com a
 * duração da consulta, então pode ser menos do que `specialtiesOnDate`.
 */
export const specialtiesForSlot = (agenda, specialties, iso, slot) =>
  specialties.filter((s) =>
    slotsOn(agenda, s.id, iso, slot.location).some((x) => isSameSlot(x, slot)),
  )

/**
 * Primeiro horário livre, mês a mês, de hoje até o horizonte:
 * - `{ status: 'found', iso, slot, specialtyId }`
 * - `{ status: 'pending', month }`: falta carregar `month` para continuar
 * - `{ status: 'none' }`: não há vaga até o horizonte
 */
export function findNextFree(agenda, specialties, modality, todayIso, horizon) {
  for (let month = monthOf(todayIso); month <= monthOf(horizon); month = addMonths(month, 1)) {
    if (!isMonthLoaded(agenda, month, specialties)) return { status: 'pending', month }
    let best = null
    specialties.forEach((s) => {
      Object.keys(agenda[month][s.id]).forEach((iso) => {
        if (iso < todayIso) return
        slotsOn(agenda, s.id, iso, modality).forEach((slot) => {
          if (!best || iso < best.iso || (iso === best.iso && slot.start < best.slot.start)) {
            best = { status: 'found', iso, slot, specialtyId: s.id }
          }
        })
      })
    })
    if (best) return best
  }
  return { status: 'none' }
}

// ---- páginas de dias (autogestão) ----

export const DAYS_PER_PAGE = 14

export const pageOfDays = (days, page) =>
  days.slice(page * DAYS_PER_PAGE, (page + 1) * DAYS_PER_PAGE)

const hasOpenDay = (days) => days.some((d) => d.slots.length > 0)

/** Última página antes de `page` com vaga, ou -1. */
export function previousOpenPage(days, page) {
  let candidate = page - 1
  while (candidate >= 0 && !hasOpenDay(pageOfDays(days, candidate))) candidate -= 1
  return candidate
}

/**
 * Primeira página com vaga a partir de `page`, carregando os dias que faltam em
 * consultas de no máximo MAX_RANGE_DAYS. `fetchDays(from, to)` devolve a
 * resposta da API. O resultado traz os dias acumulados e `page: -1` se não há
 * vaga até o horizonte.
 */
export async function seekOpenPage({ days, horizon }, page, { todayIso, modality, fetchDays }) {
  let loaded = days
  let limit = horizon
  for (let current = page; ; current += 1) {
    while (loaded.length < (current + 1) * DAYS_PER_PAGE) {
      const from = addDays(todayIso, loaded.length)
      if (limit && from > limit) break
      const data = await fetchDays(from, addDays(from, MAX_RANGE_DAYS - 1))
      limit = horizonOf(data.last_date, todayIso)
      if (data.days.length === 0) break
      loaded = [
        ...loaded,
        ...data.days.map((d) => ({ ...d, slots: slotsOfModality(d.slots, modality) })),
      ]
    }
    const visible = pageOfDays(loaded, current)
    if (visible.length === 0) return { days: loaded, horizon: limit, page: -1 }
    if (hasOpenDay(visible)) return { days: loaded, horizon: limit, page: current }
  }
}
