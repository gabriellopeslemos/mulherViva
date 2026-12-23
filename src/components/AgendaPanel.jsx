import { useCallback, useEffect, useMemo, useState } from 'react'
import { adminApi } from '../lib/adminSession'
import { useForceable } from '../lib/useForceable'
import { useResource } from '../lib/useResource'
import { useToast } from '../lib/useToast'
import Toast from './Toast'
import TimeGrid from './agenda/TimeGrid'
import ListView from './agenda/ListView'
import MonthGrid from './agenda/MonthGrid'
import {
  ApptDetails,
  ApptForm,
  ConfirmDialog,
  ConflictDialog,
  OverrideDetails,
  OverrideForm,
  ScheduleList,
  SlotActions,
} from './agenda/Sheets'
import { useSchedule } from './agenda/useSchedule'
import {
  MONTHS_LONG,
  MONTHS_SHORT,
  addDays,
  deletionNotice,
  fmtDayLabel,
  fmtMin,
  minToTime,
  parseIso,
  snap,
  startOfToday,
  startOfWeek,
  timeToMin,
  toIso,
} from './agenda/utils'
import '../styles/agenda.css'

function useMediaQuery(query) {
  const [matches, setMatches] = useState(() => window.matchMedia(query).matches)
  useEffect(() => {
    const mq = window.matchMedia(query)
    const onChange = (e) => setMatches(e.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [query])
  return matches
}

const loadSpecialties = async () =>
  (await adminApi.get('/api/admin/specialties')).filter((s) => s.active)

export default function AgendaPanel({ onClose }) {
  const isMobile = useMediaQuery('(max-width: 760px)')
  const [viewChoice, setView] = useState('week')
  const view = isMobile && viewChoice === 'week' ? 'day' : viewChoice
  const [anchor, setAnchor] = useState(startOfToday)
  const [showCancelled, setShowCancelled] = useState(false)
  const [modal, setModal] = useState(null)
  const [notifyOnCancel, setNotifyOnCancel] = useState(true)
  const [busy, setBusy] = useState(false)
  const [toast, showToast] = useToast()
  const [gcal, setGcal] = useState(null)

  const days = useMemo(() => {
    if (view === 'month') {
      const first = new Date(anchor.getFullYear(), anchor.getMonth(), 1)
      const last = new Date(anchor.getFullYear(), anchor.getMonth() + 1, 0)
      const start = startOfWeek(first)
      const end = addDays(startOfWeek(last), 6)
      const out = []
      for (let d = start; d <= end; d = addDays(d, 1)) out.push(toIso(d))
      return out
    }
    if (view !== 'week') return [toIso(anchor)]
    const monday = startOfWeek(anchor)
    return Array.from({ length: 7 }, (_, i) => toIso(addDays(monday, i)))
  }, [anchor, view])

  useEffect(() => {
    document.body.style.overflow = 'hidden'
    return () => {
      document.body.style.overflow = ''
    }
  }, [])

  const refreshGcalStatus = useCallback(() => {
    adminApi
      .get('/api/admin/google-calendar/status')
      .then(setGcal)
      .catch(() => {})
  }, [])

  useEffect(() => {
    refreshGcalStatus()
    window.addEventListener('focus', refreshGcalStatus)
    return () => window.removeEventListener('focus', refreshGcalStatus)
  }, [refreshGcalStatus])

  const specialtyList = useResource(loadSpecialties, [])
  const specialties = specialtyList.data
  const schedule = useSchedule(showToast)

  // Range data: appointments + overrides for the visible days.
  const [from, to] = [days[0], days[days.length - 1]]
  const loadRange = useCallback(async () => {
    const query = `date_from=${from}&date_to=${to}`
    const [appointments, overrides] = await Promise.all([
      adminApi.get(`/api/admin/appointments?${query}`),
      adminApi.get(`/api/admin/availability/overrides?${query}`),
    ])
    return { appointments, overrides }
  }, [from, to])
  const range = useResource(loadRange, { appointments: [], overrides: [] })
  const { appointments, overrides } = range.data
  const refresh = range.reload
  const setAppointments = (change) =>
    range.setData((d) => ({ ...d, appointments: change(d.appointments) }))
  const setOverrides = (change) =>
    range.setData((d) => ({ ...d, overrides: change(d.overrides) }))

  const failedLoads = [specialtyList, schedule, range].filter((r) => r.failed)

  const specialtiesById = useMemo(
    () => Object.fromEntries(specialties.map((s) => [s.id, s])),
    [specialties],
  )

  const visibleAppointments = useMemo(
    () => appointments.filter((a) => showCancelled || a.status !== 'cancelled'),
    [appointments, showCancelled],
  )

  const pendingCount = useMemo(
    () => appointments.filter((a) => a.status === 'pending').length,
    [appointments],
  )

  // Full 00:00–24:00 day; the grid scrolls vertically.
  const gridStart = 0
  const gridEnd = 24 * 60

  /* ---------- actions ---------- */

  const moveConflict = useForceable()

  const moveAppointment = async (appt, newDate, newStartMin) => {
    const dur = timeToMin(appt.end_time) - timeToMin(appt.start_time)
    const place = {
      date: newDate,
      start_time: minToTime(newStartMin),
      end_time: minToTime(newStartMin + dur),
    }
    const show = (next) =>
      setAppointments((list) => list.map((a) => (a.id === appt.id ? next : a)))
    // O cartão muda de lugar na hora e volta se o servidor recusar.
    const save = async (force) => {
      show({ ...appt, ...place })
      try {
        return await adminApi.patch(`/api/admin/appointments/${appt.id}`, {
          ...place,
          force,
          notify_email: false,
        })
      } catch (err) {
        show(appt)
        throw err
      }
    }
    try {
      const updated = await moveConflict.attempt(save, () => ({
        title: 'Horário ocupado',
        message: `Já existe uma consulta nesse horário. Mover a consulta de ${appt.client_name} mesmo assim?`,
        confirmLabel: 'Mover mesmo assim',
      }))
      if (!updated) return
      show(updated)
      showToast(
        `Consulta de ${appt.client_name} movida para ${fmtDayLabel(newDate)}, ${fmtMin(newStartMin)}.`,
      )
    } catch (err) {
      showToast(err.detail || 'Não foi possível mover a consulta.', 'error')
    }
  }

  const setApptStatus = async (appt, status, notifyEmail = true) => {
    setBusy(true)
    try {
      const updated = await adminApi.patch(
        `/api/admin/appointments/${appt.id}`,
        { status, notify_email: notifyEmail },
      )
      setAppointments((list) => list.map((a) => (a.id === appt.id ? updated : a)))
      setModal(null)
      showToast(
        status === 'confirmed' ? 'Consulta confirmada.' : 'Consulta marcada como cancelada.',
      )
    } catch (err) {
      showToast(err.detail || 'Não foi possível atualizar.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const deleteAppt = async (appt) => {
    setBusy(true)
    try {
      await adminApi.delete(`/api/admin/appointments/${appt.id}`)
      setAppointments((list) => list.filter((a) => a.id !== appt.id))
      setModal(null)
      showToast('Consulta excluída.')
    } catch (err) {
      showToast(err.detail || 'Não foi possível excluir.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const submitAppt = async (payload, existingId) => {
    if (existingId) {
      const updated = await adminApi.patch(
        `/api/admin/appointments/${existingId}`,
        payload,
      )
      setAppointments((list) => list.map((a) => (a.id === existingId ? updated : a)))
      showToast('Consulta atualizada.')
    } else {
      const createPayload = { ...payload }
      delete createPayload.notify_email
      const created = await adminApi.post('/api/admin/appointments', createPayload)
      if (days.includes(created.date)) setAppointments((list) => [...list, created])
      showToast('Consulta criada.')
    }
    setModal(null)
    refresh()
  }

  const submitOverride = async (payload) => {
    const created = await adminApi.post('/api/admin/availability/overrides', payload)
    if (days.includes(created.date)) setOverrides((list) => [...list, created])
    setModal(null)
    showToast(payload.kind === 'block' ? 'Horário bloqueado.' : 'Horário extra aberto.')
    refresh()
  }

  const deleteOverride = async (ov) => {
    setBusy(true)
    try {
      await adminApi.delete(`/api/admin/availability/overrides/${ov.id}`)
      setOverrides((list) => list.filter((o) => o.id !== ov.id))
      setModal(null)
      showToast(ov.kind === 'block' ? 'Bloqueio removido.' : 'Horário extra removido.')
    } catch (err) {
      showToast(err.detail || 'Não foi possível remover.', 'error')
    } finally {
      setBusy(false)
    }
  }

  /* ---------- header labels & navigation ---------- */

  const navStep = view === 'week' ? 7 : 1
  const goToday = () => setAnchor(startOfToday())
  const navigate = (dir) =>
    setAnchor((d) =>
      view === 'month'
        ? new Date(d.getFullYear(), d.getMonth() + dir, 1)
        : addDays(d, dir * navStep),
    )

  const rangeLabel = useMemo(() => {
    if (view === 'month') {
      return `${MONTHS_LONG[anchor.getMonth()]} de ${anchor.getFullYear()}`
    }
    if (view !== 'week') {
      const d = anchor
      return `${d.getDate()} de ${MONTHS_LONG[d.getMonth()]} ${d.getFullYear()}`
    }
    const first = parseIso(days[0])
    const last = parseIso(days[6])
    if (first.getMonth() === last.getMonth()) {
      return `${first.getDate()} – ${last.getDate()} de ${MONTHS_LONG[first.getMonth()]} ${last.getFullYear()}`
    }
    return `${first.getDate()} ${MONTHS_SHORT[first.getMonth()]} – ${last.getDate()} ${MONTHS_SHORT[last.getMonth()]} ${last.getFullYear()}`
  }, [anchor, days, view])

  const dayStrip = useMemo(() => {
    if (!isMobile) return []
    const base = addDays(startOfToday(), -1)
    return Array.from({ length: 21 }, (_, i) => addDays(base, i))
  }, [isMobile])

  /* ---------- modal helpers ---------- */

  const defaultNewApptInitial = (dateIso, startMin) => {
    const spec = specialties[0]
    const dur = spec?.slot_duration_min || 60
    return {
      date: dateIso,
      start_time: minToTime(startMin),
      end_time: minToTime(Math.min(startMin + dur, 23 * 60 + 59)),
    }
  }

  const connectGoogleCalendar = async () => {
    try {
      const { auth_url } = await adminApi.post('/api/admin/google-calendar/connect', null)
      window.open(auth_url, '_blank', 'noopener')
      showToast('Conclua a autorização na nova aba.')
    } catch (err) {
      showToast(err.detail || 'Não foi possível conectar.', 'error')
    }
  }

  const disconnectGoogleCalendar = async () => {
    setBusy(true)
    try {
      await adminApi.delete('/api/admin/google-calendar/connection')
      setModal(null)
      refreshGcalStatus()
      showToast('Google Agenda desconectada.')
    } catch (err) {
      showToast(err.detail || 'Não foi possível desconectar.', 'error')
    } finally {
      setBusy(false)
    }
  }

  const openNewAppt = () => {
    const now = new Date()
    const startMin = snap(now.getHours() * 60 + now.getMinutes() + 60, 30)
    setModal({
      type: 'appt-form',
      initial: defaultNewApptInitial(toIso(anchor), Math.min(startMin, 22 * 60)),
    })
  }

  return (
    <div className="ag-root" role="dialog" aria-modal="true" aria-label="Agenda da clínica">
      <header className="ag-topbar">
        <div className="ag-topbar__left">
          <button type="button" className="ag-iconbtn" onClick={onClose} aria-label="Fechar agenda">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" aria-hidden="true">
              <path d="M6 6l12 12M18 6 6 18" />
            </svg>
          </button>
          <div className="ag-topbar__title">
            <h2>Agenda</h2>
            <span>{rangeLabel}</span>
          </div>
        </div>

        {view !== 'list' && (
        <div className="ag-topbar__nav">
          <button
            type="button"
            className="ag-iconbtn"
            onClick={() => navigate(-1)}
            aria-label={
              view === 'month' ? 'Mês anterior' : view === 'week' ? 'Semana anterior' : 'Dia anterior'
            }
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="m14.5 6-6 6 6 6" />
            </svg>
          </button>
          <div className="ag-segment" role="radiogroup" aria-label="Período">
            {[
              ['week', isMobile ? 'Dia' : 'Semana'],
              ['month', 'Mês'],
            ].map(([value, label]) => (
              <button
                key={value}
                type="button"
                role="radio"
                aria-checked={value === 'month' ? view === 'month' : view !== 'month'}
                className={
                  (value === 'month' ? view === 'month' : view !== 'month') ? 'is-selected' : ''
                }
                onClick={() => setView(value)}
              >
                {label}
              </button>
            ))}
          </div>
          <button
            type="button"
            className="ag-iconbtn"
            onClick={() => navigate(1)}
            aria-label={
              view === 'month' ? 'Próximo mês' : view === 'week' ? 'Próxima semana' : 'Próximo dia'
            }
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="m9.5 6 6 6-6 6" />
            </svg>
          </button>
        </div>
        )}

        <div className="ag-topbar__right">
          <div className="ag-segment ag-segment--views" role="radiogroup" aria-label="Visualização">
              {[
                ['list', 'Consultas'],
                ['week', 'Calendário'],
              ].map(([value, label]) => (
                <button
                  key={value}
                  type="button"
                  role="radio"
                  aria-checked={value === 'list' ? view === 'list' : view !== 'list'}
                  className={
                    (value === 'list' ? view === 'list' : view !== 'list') ? 'is-selected' : ''
                  }
                  onClick={() => setView(value)}
                >
                  {label}
                </button>
              ))}
            </div>
          <button
            type="button"
            className="ag-btn ag-btn--ghost ag-btn--sm"
            onClick={() => setModal({ type: 'schedules' })}
            aria-label="Programações"
          >
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <circle cx="12" cy="12" r="8.5" />
              <path d="M12 7.5V12l3 2" />
            </svg>
            <span className="ag-hide-mobile">Programações</span>
          </button>
          {gcal?.configured && (
            <button
              type="button"
              className="ag-btn ag-btn--ghost ag-btn--sm"
              onClick={() =>
                gcal.connected
                  ? setModal({ type: 'gcal-disconnect' })
                  : connectGoogleCalendar()
              }
            >
              {gcal.connected ? 'Google Agenda conectada' : 'Conectar Google Agenda'}
            </button>
          )}
          {!isMobile && (
            <button type="button" className="ag-btn ag-btn--primary ag-btn--sm" onClick={openNewAppt}>
              + Nova consulta
            </button>
          )}
        </div>
      </header>

      {isMobile && view === 'day' && (
        <div className="ag-daystrip" role="tablist" aria-label="Escolher dia">
          {dayStrip.map((d) => {
            const iso = toIso(d)
            const isActive = iso === toIso(anchor)
            const isToday = iso === toIso(startOfToday())
            return (
              <button
                key={iso}
                type="button"
                role="tab"
                aria-selected={isActive}
                className={`ag-daystrip__day${isActive ? ' is-active' : ''}${isToday ? ' is-today' : ''}`}
                onClick={() => setAnchor(d)}
              >
                <span>{['D', 'S', 'T', 'Q', 'Q', 'S', 'S'][d.getDay()]}</span>
                <strong>{d.getDate()}</strong>
              </button>
            )
          })}
        </div>
      )}

      {view !== 'list' && (
      <div className="ag-legend">
        <span className="ag-legend__item">
          <i className="ag-legend__dot ag-legend__dot--confirmed" /> Confirmada
        </span>
        <span className="ag-legend__item">
          <i className="ag-legend__dot ag-legend__dot--pending" /> Aguardando
          {pendingCount > 0 && <em className="ag-legend__count">{pendingCount}</em>}
        </span>
        <span className="ag-legend__item">
          <i className="ag-legend__dot ag-legend__dot--block" /> Bloqueado
        </span>
        <span className="ag-legend__item">
          <i className="ag-legend__dot ag-legend__dot--open" /> Extra
        </span>
        <div className="ag-legend__right">
          <button type="button" className="ag-legend__today" onClick={goToday}>
            Ir para data de hoje
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
              <path d="M9.5 6 15.5 12 9.5 18" />
            </svg>
          </button>
          <label className="ag-legend__toggle">
            <input
              type="checkbox"
              checked={showCancelled}
              onChange={(e) => setShowCancelled(e.target.checked)}
            />
            Mostrar canceladas
          </label>
        </div>
      </div>
      )}

      {failedLoads.length > 0 ? (
        <div className="ag-empty">
          <p>Não foi possível carregar a agenda.</p>
          <button
            type="button"
            className="ag-btn ag-btn--primary"
            onClick={() => failedLoads.forEach((r) => r.reload())}
          >
            Tentar novamente
          </button>
        </div>
      ) : view === 'list' ? (
        <ListView
          dateIso={toIso(anchor)}
          appointments={appointments}
          specialtiesById={specialtiesById}
          onOpen={(appt) => setModal({ type: 'appt-details', appt })}
          onEdit={(appt) => setModal({ type: 'appt-form', initial: appt, editId: appt.id })}
          onCancel={(appt) => {
            setNotifyOnCancel(true)
            setModal({ type: 'confirm-cancel', appt })
          }}
        />
      ) : view === 'month' ? (
        <MonthGrid
          days={days}
          month={anchor.getMonth()}
          appointments={visibleAppointments}
          specialtiesById={specialtiesById}
          onDayTap={(date) => {
            setAnchor(date)
            setView('week')
          }}
          onApptTap={(appt) => setModal({ type: 'appt-details', appt })}
        />
      ) : (
        <TimeGrid
          days={days}
          startMin={gridStart}
          endMin={gridEnd}
          appointments={visibleAppointments}
          overrides={overrides}
          periods={schedule.periods}
          rules={schedule.rules}
          specialtiesById={specialtiesById}
          onApptTap={(appt) => setModal({ type: 'appt-details', appt })}
          onOverrideTap={(ov) => setModal({ type: 'override-details', ov })}
          onEmptyTap={(dateIso, startMin) =>
            setModal({ type: 'slot-actions', dateIso, startMin })
          }
          onMove={moveAppointment}
        />
      )}

      {isMobile && (
        <button type="button" className="ag-fab" onClick={openNewAppt} aria-label="Nova consulta">
          <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinecap="round" aria-hidden="true">
            <path d="M12 5v14M5 12h14" />
          </svg>
        </button>
      )}

      {/* ---------- modals ---------- */}

      {modal?.type === 'appt-details' && (
        <ApptDetails
          appt={appointments.find((a) => a.id === modal.appt.id) || modal.appt}
          specialty={specialtiesById[modal.appt.specialty_id]}
          busy={busy}
          onStatus={(status) => setApptStatus(modal.appt, status)}
          onCancelAppt={() => {
            setNotifyOnCancel(true)
            setModal({ type: 'confirm-cancel', appt: modal.appt })
          }}
          onEdit={() =>
            setModal({ type: 'appt-form', initial: modal.appt, editId: modal.appt.id })
          }
          onDelete={() => setModal({ type: 'confirm-delete', appt: modal.appt })}
          onClose={() => setModal(null)}
        />
      )}

      {modal?.type === 'appt-form' && (
        <ApptForm
          title={modal.editId ? 'Editar consulta' : 'Nova consulta'}
          initial={modal.initial}
          specialties={specialties}
          onSubmit={(payload) => submitAppt(payload, modal.editId)}
          onClose={() => setModal(null)}
        />
      )}

      {modal?.type === 'slot-actions' && (
        <SlotActions
          dateIso={modal.dateIso}
          startMin={modal.startMin}
          onCreate={() =>
            setModal({
              type: 'appt-form',
              initial: defaultNewApptInitial(modal.dateIso, modal.startMin),
            })
          }
          onBlock={() =>
            setModal({
              type: 'override-form',
              kind: 'block',
              initial: { date: modal.dateIso, startMin: modal.startMin },
            })
          }
          onOpen={() =>
            setModal({
              type: 'override-form',
              kind: 'open',
              initial: { date: modal.dateIso, startMin: modal.startMin },
            })
          }
          onClose={() => setModal(null)}
        />
      )}

      {modal?.type === 'override-form' && (
        <OverrideForm
          kind={modal.kind}
          initial={modal.initial}
          specialties={specialties}
          onSubmit={submitOverride}
          onClose={() => setModal(null)}
        />
      )}

      {modal?.type === 'override-details' && (
        <OverrideDetails
          ov={modal.ov}
          specialty={modal.ov.specialty_id ? specialtiesById[modal.ov.specialty_id] : null}
          busy={busy}
          onDelete={() => deleteOverride(modal.ov)}
          onClose={() => setModal(null)}
        />
      )}

      {modal?.type === 'confirm-delete' && (
        <ConfirmDialog
          title="Excluir consulta"
          message={`Excluir definitivamente a consulta de ${modal.appt.client_name} em ${fmtDayLabel(modal.appt.date)}? Essa ação não pode ser desfeita. ${deletionNotice(modal.appt)}`.trim()}
          confirmLabel="Excluir"
          danger
          busy={busy}
          onConfirm={() => deleteAppt(modal.appt)}
          onCancel={() => setModal({ type: 'appt-details', appt: modal.appt })}
        />
      )}

      {modal?.type === 'confirm-cancel' && (
        <ConfirmDialog
          title="Cancelar consulta"
          message={`Marcar a consulta de ${modal.appt.client_name} em ${fmtDayLabel(modal.appt.date)} como cancelada?`}
          confirmLabel="Marcar como cancelada"
          danger
          busy={busy}
          onConfirm={() => setApptStatus(modal.appt, 'cancelled', notifyOnCancel)}
          onCancel={() => setModal({ type: 'appt-details', appt: modal.appt })}
          notifyCheckbox={
            modal.appt.client_email
              ? {
                  checked: notifyOnCancel,
                  onChange: setNotifyOnCancel,
                  label: 'Avisar a paciente por e-mail',
                }
              : null
          }
        />
      )}

      {modal?.type === 'gcal-disconnect' && (
        <ConfirmDialog
          title="Google Agenda"
          message={`Conectado como ${gcal?.email}. Desconectar? Novas consultas deixarão de ser criadas na agenda até reconectar.`}
          confirmLabel="Desconectar"
          danger
          busy={busy}
          onConfirm={disconnectGoogleCalendar}
          onCancel={() => setModal(null)}
        />
      )}

      {(modal?.type === 'schedules' || schedule.conflict.question) && (
        <ScheduleList schedule={schedule} onClose={() => setModal(null)} />
      )}

      {moveConflict.question && <ConflictDialog conflict={moveConflict} />}

      <Toast toast={toast} />
    </div>
  )
}
