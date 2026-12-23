import { useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import {
  daysBetween,
  isSameSlot,
  pageOfDays,
  parseIsoDate,
  previousOpenPage,
  seekOpenPage,
  slotKey,
  toIsoDate,
} from '../lib/slots'

const WEEKDAY_LABELS = ['Dom', 'Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb']
const MONTH_LABELS = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez']
const STATUS_LABELS = {
  pending: 'Aguardando confirmação',
  confirmed: 'Confirmada',
  cancelled: 'Cancelada',
  completed: 'Realizada',
  no_show: 'Não compareceu',
}

function formatLongDate(iso) {
  return parseIsoDate(iso).toLocaleDateString('pt-BR', { weekday: 'long', day: 'numeric', month: 'long' })
}

export default function ManageBooking({ token, onClose }) {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)
  const [mode, setMode] = useState('view') // view | reschedule | done
  // Dias carregados de hoje em diante, já só com a modalidade da consulta;
  // `page` é a página à mostra (-1 quando não há vaga até `horizon`).
  const [agenda, setAgenda] = useState(null)
  const [loadingPage, setLoadingPage] = useState(false)
  const lastRequest = useRef(0)
  const [selectedDate, setSelectedDate] = useState(null)
  const [selectedSlot, setSelectedSlot] = useState(null)
  const [actionError, setActionError] = useState(null)
  const [busy, setBusy] = useState(false)
  const [resultMsg, setResultMsg] = useState(null)

  useEffect(() => {
    api
      .get(`/api/bookings/manage/${token}`)
      .then(setData)
      .catch((err) =>
        setError(err.status === 404 ? 'Agendamento não encontrado.' : 'Não foi possível carregar o agendamento.'),
      )
  }, [token])

  const todayIso = toIsoDate(new Date())

  const seekPage = async (from, page) => {
    lastRequest.current += 1
    const request = lastRequest.current
    setLoadingPage(true)
    try {
      const found = await seekOpenPage(from, page, {
        todayIso,
        modality: data.type,
        fetchDays: (first, last) =>
          api.get(`/api/bookings/manage/${token}/slots?date_from=${first}&date_to=${last}`),
      })
      if (request !== lastRequest.current) return
      // Nada dali em diante: fica na última página anterior com vaga, se houver.
      const shown = found.page === -1 ? previousOpenPage(found.days, page + 1) : found.page
      setAgenda({ ...found, page: shown, atEnd: found.page === -1 })
    } catch {
      if (request === lastRequest.current) setActionError('Não foi possível carregar os horários.')
    } finally {
      if (request === lastRequest.current) setLoadingPage(false)
    }
  }

  const clearSelection = () => {
    setSelectedDate(null)
    setSelectedSlot(null)
  }

  // `message` explica por que os horários foram recarregados e segue à mostra.
  const loadSlots = ({ page = 0, message = null } = {}) => {
    setMode('reschedule')
    setAgenda(null)
    clearSelection()
    setActionError(message)
    seekPage({ days: [], horizon: null }, page)
  }

  const nextPage = () => {
    clearSelection()
    setActionError(null)
    seekPage(agenda, agenda.page + 1)
  }

  const previousPage = () => {
    clearSelection()
    setAgenda((a) => ({ ...a, page: previousOpenPage(a.days, a.page), atEnd: false }))
  }

  const visibleDays = agenda ? pageOfDays(agenda.days, Math.max(agenda.page, 0)) : []
  const selectedDay = visibleDays.find((d) => d.date === selectedDate) || null
  const hasPrevious = Boolean(agenda) && previousOpenPage(agenda.days, agenda.page) >= 0
  const hasNext =
    Boolean(agenda) &&
    !agenda.atEnd &&
    visibleDays.length > 0 &&
    visibleDays[visibleDays.length - 1].date < agenda.horizon

  const handleCancel = async () => {
    setBusy(true)
    setActionError(null)
    try {
      const updated = await api.post(`/api/bookings/manage/${token}/cancel`)
      setData(updated)
      setResultMsg('Sua consulta foi cancelada. Enviamos um e-mail de confirmação.')
      setMode('done')
    } catch (err) {
      setActionError(err.detail || 'Não foi possível cancelar.')
    } finally {
      setBusy(false)
    }
  }

  const handleReschedule = async () => {
    if (!selectedSlot) return
    setBusy(true)
    setActionError(null)
    try {
      const updated = await api.post(`/api/bookings/manage/${token}/reschedule`, {
        date: selectedDate,
        start: selectedSlot.start,
      })
      setData(updated)
      setResultMsg('Sua consulta foi reagendada com sucesso.')
      setMode('done')
    } catch (err) {
      if (err.status === 409) {
        loadSlots({
          page: agenda.page,
          message: 'Esse horário acabou de ser reservado. Escolha outro.',
        })
      } else {
        setActionError(err.detail || 'Não foi possível reagendar.')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="manage-overlay">
      <div className="manage-card">
        <button className="manage-close" type="button" onClick={onClose} aria-label="Fechar">
          ×
        </button>

        {error ? (
          <>
            <h2>Ops!</h2>
            <p>{error}</p>
          </>
        ) : !data ? (
          <p>Carregando...</p>
        ) : mode === 'done' ? (
          <>
            <h2>Pronto!</h2>
            <p>{resultMsg}</p>
            {data.status !== 'cancelled' && (
              <p className="manage-detail">
                {`${formatLongDate(data.date)} às ${data.start_time.slice(0, 5)}`}
              </p>
            )}
            <button className="btn btn-outline" type="button" onClick={onClose}>
              Voltar ao site
            </button>
          </>
        ) : (
          <>
            <p className="eyebrow">Gerenciar agendamento</p>
            <h2>{data.specialty_name}</h2>
            <p className="manage-detail">
              {`${formatLongDate(data.date)} às ${data.start_time.slice(0, 5)} · `}
              <strong>{STATUS_LABELS[data.status] || data.status}</strong>
            </p>

            {!data.can_modify ? (
              <p className="manage-note">
                Este agendamento não pode mais ser alterado online (prazo de {data.cancellation_window_hours}h antes da
                consulta). Entre em contato conosco para qualquer mudança.
              </p>
            ) : mode === 'view' ? (
              <div className="manage-actions">
                <button className="btn btn-primary" type="button" onClick={() => loadSlots()}>
                  Reagendar
                </button>
                <button className="btn btn-outline manage-danger" type="button" onClick={handleCancel} disabled={busy}>
                  {busy ? 'Cancelando...' : 'Cancelar consulta'}
                </button>
              </div>
            ) : (
              <div className="manage-reschedule">
                <span className="booking-step__label">Escolha um novo horário</span>
                {!agenda && <p className="booking-hint">Carregando horários...</p>}
                {agenda?.page === -1 && (
                  <p className="booking-hint">Sem horários disponíveis nos próximos {daysBetween(todayIso, agenda.horizon)} dias.</p>
                )}
                {agenda && (
                  <div className="booking-chips">
                    {visibleDays.map((d) => {
                      const date = parseIsoDate(d.date)
                      return (
                        <button
                          key={d.date}
                          type="button"
                          disabled={!d.slots.length}
                          className={`booking-chip booking-chip--day${selectedDate === d.date ? ' is-selected' : ''}`}
                          onClick={() => {
                            setSelectedDate(d.date)
                            setSelectedSlot(null)
                          }}
                        >
                          <span className="booking-chip__weekday">{WEEKDAY_LABELS[date.getDay()]}</span>
                          <span className="booking-chip__date">
                            {date.getDate()} {MONTH_LABELS[date.getMonth()]}
                          </span>
                        </button>
                      )
                    })}
                  </div>
                )}
                {(hasPrevious || hasNext) && (
                  <div className="manage-actions">
                    <button
                      className="btn btn-outline"
                      type="button"
                      onClick={previousPage}
                      disabled={!hasPrevious || loadingPage || busy}
                    >
                      Datas anteriores
                    </button>
                    <button
                      className="btn btn-outline"
                      type="button"
                      onClick={nextPage}
                      disabled={!hasNext || loadingPage || busy}
                    >
                      {loadingPage ? 'Buscando...' : 'Próximas datas'}
                    </button>
                  </div>
                )}
                {selectedDay && (
                  <div className="booking-chips">
                    {selectedDay.slots.map((slot) => (
                      <button
                        key={slotKey(slot)}
                        type="button"
                        className={`booking-chip${isSameSlot(selectedSlot, slot) ? ' is-selected' : ''}`}
                        onClick={() => setSelectedSlot(slot)}
                      >
                        {slot.start.slice(0, 5)}
                      </button>
                    ))}
                  </div>
                )}
                <div className="manage-actions">
                  <button className="btn btn-primary" type="button" onClick={handleReschedule} disabled={!selectedSlot || busy}>
                    {busy ? 'Salvando...' : 'Confirmar novo horário'}
                  </button>
                  <button className="btn btn-outline" type="button" onClick={() => setMode('view')}>
                    Voltar
                  </button>
                </div>
              </div>
            )}

            {actionError && <p className="booking-error">{actionError}</p>}
          </>
        )}
      </div>
    </div>
  )
}
