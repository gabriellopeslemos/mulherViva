import { test, expect } from '@playwright/test'
import {
  newApi,
  adminApi,
  specialtyBySlug,
  openDay,
  createPeriod,
  createRule,
  backendWeekday,
  futureDate,
  getSlots,
  bookViaApi,
  listAppointments,
  clearAvailability,
  resetSettings,
  setSettings,
} from './helpers/api.js'

const MONTHS_LONG = [
  'janeiro', 'fevereiro', 'março', 'abril', 'maio', 'junho',
  'julho', 'agosto', 'setembro', 'outubro', 'novembro', 'dezembro',
]
const MONTHS_SHORT = ['jan', 'fev', 'mar', 'abr', 'mai', 'jun', 'jul', 'ago', 'set', 'out', 'nov', 'dez']

const hhmm = (t) => t.slice(0, 5)
const parts = (iso) => iso.split('-').map(Number) // [y, m, d]

/**
 * Abre a LP, navega até o mês de `date`, escolhe o dia e devolve o radiogroup de
 * horários. A modalidade padrão da LP é "Online" (Brasília está oculta), por isso
 * os testes usam regras `online`.
 */
async function openLpDay(page, date) {
  const [y, m, d] = parts(date)
  await page.goto('/')
  await page.locator('#agendamento').scrollIntoViewIfNeeded()
  // Navega mês a mês (hoje em São Paulo -> mês de `date`), confirmando cada título.
  const [ty, tm] = parts(futureDate(0))
  const monthHeading = (yy, mm) => page.getByText(new RegExp(`^${MONTHS_LONG[mm]} ${yy}$`, 'i'))
  await expect(monthHeading(ty, tm - 1)).toBeVisible()
  const monthsAhead = (y - ty) * 12 + (m - tm)
  for (let i = 1; i <= monthsAhead; i++) {
    const idx = tm - 1 + i
    await page.getByRole('button', { name: 'Próximo mês' }).click()
    await expect(monthHeading(ty + Math.floor(idx / 12), idx % 12)).toBeVisible()
  }
  const day = page.getByRole('button', {
    name: new RegExp(`^${d} de ${MONTHS_LONG[m - 1]}, com horários disponíveis`),
  })
  await expect(day).toBeEnabled()
  await day.click()
  const group = page.getByRole('radiogroup', { name: 'Horários disponíveis' })
  await expect(group).toBeVisible()
  return group
}

async function findAppointment(admin, id, date) {
  const list = await listAppointments(admin, { date_from: date, date_to: date })
  return list.find((a) => a.id === id)
}

test.describe('autogestão pelo link', () => {
  let admin
  let api

  test.beforeEach(async () => {
    admin = await adminApi()
    api = await newApi()
    await clearAvailability(admin.ctx)
    await resetSettings(admin.ctx)
  })

  test.afterEach(async () => {
    await clearAvailability(admin.ctx)
    await resetSettings(admin.ctx)
    await admin.dispose()
    await api.dispose()
  })

  test('cancelar pelo link: status vira cancelled e o horário é liberado', async ({ page }) => {
    const date = futureDate(4)
    const { cleanup } = await openDay(admin.ctx, date, { location: 'online' })
    let appt
    try {
      const spec = await specialtyBySlug(api)
      const before = await getSlots(api, spec.id, date)
      expect(before.length).toBeGreaterThan(0)
      const slot = before[0]
      const start = hhmm(slot.start)

      appt = await bookViaApi(api, { specialtyId: spec.id, date, start: slot.start, type: 'online' })
      expect(appt.token).toBeTruthy()

      // Ocupado: some da API e da LP.
      expect((await getSlots(api, spec.id, date)).map((s) => hhmm(s.start))).not.toContain(start)
      const groupBusy = await openLpDay(page, date)
      await expect(groupBusy.getByRole('radio', { name: start })).toHaveCount(0)
      await expect(groupBusy.getByRole('radio').first()).toBeVisible()

      // Autogestão (overlay lido de ?manage=).
      await page.goto(`/?manage=${appt.token}`)
      const card = page.locator('.manage-card') // overlay de autogestão
      await expect(card.getByText('Gerenciar agendamento')).toBeVisible()
      await expect(card.getByRole('heading', { name: spec.name })).toBeVisible()
      await expect(card.getByText(new RegExp(`às ${start} ·`))).toBeVisible()
      await card.getByRole('button', { name: 'Cancelar consulta' }).click()
      await expect(card.getByRole('heading', { name: 'Pronto!' })).toBeVisible()
      await expect(card.getByText('Sua consulta foi cancelada.')).toBeVisible()

      // API pública de autogestão + API admin.
      const managed = await (await api.get(`/api/bookings/manage/${appt.token}`)).json()
      expect(managed.status).toBe('cancelled')
      expect(managed.can_modify).toBe(false)
      expect((await findAppointment(admin.ctx, appt.id, date)).status).toBe('cancelled')

      // Slot liberado: reaparece em /api/slots e na LP.
      await expect
        .poll(async () => (await getSlots(api, spec.id, date)).map((s) => hhmm(s.start)))
        .toContain(start)
      const groupFree = await openLpDay(page, date)
      await expect(groupFree.getByRole('radio', { name: start })).toBeVisible()
    } finally {
      if (appt) await admin.ctx.patch(`/api/admin/appointments/${appt.id}`, { data: { status: 'cancelled' } })
      await cleanup()
    }
  })

  test('reagendar pelo link: slot antigo liberado, novo ocupado e admin atualizado', async ({ page }) => {
    const oldDate = futureDate(4)
    const newDate = futureDate(11) // mesmo dia da semana, dentro dos 14 dias da tela
    const { cleanup } = await openDay(admin.ctx, oldDate, { location: 'online' })
    let appt
    try {
      const spec = await specialtyBySlug(api)
      const oldSlots = await getSlots(api, spec.id, oldDate)
      const newSlots = await getSlots(api, spec.id, newDate)
      expect(oldSlots.length).toBeGreaterThan(1)
      expect(newSlots.length).toBeGreaterThan(1)
      const oldStart = hhmm(oldSlots[0].start)
      const target = newSlots[1]
      const newStart = hhmm(target.start)

      appt = await bookViaApi(api, { specialtyId: spec.id, date: oldDate, start: oldSlots[0].start, type: 'online' })
      expect((await getSlots(api, spec.id, oldDate)).map((s) => hhmm(s.start))).not.toContain(oldStart)

      await page.goto(`/?manage=${appt.token}`)
      const card = page.locator('.manage-card') // overlay de autogestão
      await expect(card.getByText('Gerenciar agendamento')).toBeVisible()
      await card.getByRole('button', { name: 'Reagendar' }).click()
      await expect(card.getByText('Escolha um novo horário')).toBeVisible()

      const [, nm, nd] = parts(newDate)
      const dayChip = card.getByRole('button', { name: new RegExp(`^\\D+${nd} ${MONTHS_SHORT[nm - 1]}$`) })
      await expect(dayChip).toBeEnabled()
      await dayChip.click()
      const timeChip = card.getByRole('button', { name: newStart, exact: true })
      await timeChip.click()
      await card.getByRole('button', { name: 'Confirmar novo horário' }).click()

      await expect(card.getByRole('heading', { name: 'Pronto!' })).toBeVisible()
      await expect(card.getByText('Sua consulta foi reagendada com sucesso.')).toBeVisible()
      await expect(card.getByText(new RegExp(`às ${newStart}$`))).toBeVisible()

      // Slot antigo liberado, novo ocupado.
      await expect
        .poll(async () => (await getSlots(api, spec.id, oldDate)).map((s) => hhmm(s.start)))
        .toContain(oldStart)
      expect((await getSlots(api, spec.id, newDate)).map((s) => hhmm(s.start))).not.toContain(newStart)

      // Autogestão e admin enxergam data/hora novas.
      const managed = await (await api.get(`/api/bookings/manage/${appt.token}`)).json()
      expect(managed.date).toBe(newDate)
      expect(hhmm(managed.start_time)).toBe(newStart)
      expect(managed.status).not.toBe('cancelled')

      const adminView = await findAppointment(admin.ctx, appt.id, newDate)
      expect(adminView).toBeTruthy()
      expect(adminView.date).toBe(newDate)
      expect(hhmm(adminView.start_time)).toBe(newStart)
      expect(await findAppointment(admin.ctx, appt.id, oldDate)).toBeUndefined()
    } finally {
      if (appt) await admin.ctx.patch(`/api/admin/appointments/${appt.id}`, { data: { status: 'cancelled' } })
      await cleanup()
    }
  })

  test('janela de cancelamento: dentro do prazo, can_modify=false, botões ocultos e 422 no backend', async ({
    page,
  }) => {
    const date = futureDate(2)
    const { cleanup } = await openDay(admin.ctx, date, { location: 'online' })
    let appt
    try {
      const spec = await specialtyBySlug(api)
      const slot = (await getSlots(api, spec.id, date))[0]
      appt = await bookViaApi(api, { specialtyId: spec.id, date, start: slot.start, type: 'online' })

      // Controle positivo: com a janela padrão (12h) a consulta ainda é alterável.
      expect((await (await api.get(`/api/bookings/manage/${appt.token}`)).json()).can_modify).toBe(true)

      // 96h de antecedência exigida: a consulta em ~2 dias cai dentro da janela.
      await setSettings(admin.ctx, { cancellation_window_hours: 96 })
      const managed = await (await api.get(`/api/bookings/manage/${appt.token}`)).json()
      expect(managed.can_modify).toBe(false)
      expect(managed.cancellation_window_hours).toBe(96)

      await page.goto(`/?manage=${appt.token}`)
      const card = page.locator('.manage-card')
      await expect(card.getByRole('heading', { name: spec.name })).toBeVisible()
      await expect(card.getByText(/não pode mais ser alterado online \(prazo de 96h/)).toBeVisible()
      await expect(card.getByRole('button', { name: 'Reagendar' })).toHaveCount(0)
      await expect(card.getByRole('button', { name: 'Cancelar consulta' })).toHaveCount(0)

      // O backend recusa mesmo sem passar pela UI, e nada muda.
      const cancel = await api.post(`/api/bookings/manage/${appt.token}/cancel`)
      expect(cancel.status()).toBe(422)
      const resched = await api.post(`/api/bookings/manage/${appt.token}/reschedule`, {
        data: { date, start: (await getSlots(api, spec.id, date))[1].start },
      })
      expect(resched.status()).toBe(422)
      const after = await findAppointment(admin.ctx, appt.id, date)
      expect(after.status).not.toBe('cancelled')
      expect(hhmm(after.start_time)).toBe(hhmm(slot.start))
    } finally {
      if (appt) await admin.ctx.patch(`/api/admin/appointments/${appt.id}`, { data: { status: 'cancelled' } })
      await cleanup()
    }
  })

  test('token inválido: "não encontrado" na UI, 404 na API e sem vazar dados', async ({ page }) => {
    const bogus = 'token-que-nao-existe-e2e'
    const res = await api.get(`/api/bookings/manage/${bogus}`)
    expect(res.status()).toBe(404)
    expect(await res.text()).not.toMatch(/client_|email|@/)
    expect((await api.post(`/api/bookings/manage/${bogus}/cancel`)).status()).toBe(404)

    await page.goto(`/?manage=${bogus}`)
    const card = page.locator('.manage-card')
    await expect(card.getByRole('heading', { name: 'Ops!' })).toBeVisible()
    await expect(card.getByText('Agendamento não encontrado.')).toBeVisible()
    await expect(card.getByRole('button', { name: 'Reagendar' })).toHaveCount(0)
    await expect(card.getByRole('button', { name: 'Cancelar consulta' })).toHaveCount(0)
  })

  test('recuperar link: mesma mensagem para e-mail existente e inexistente', async ({ page }) => {
    const date = futureDate(4)
    const { cleanup } = await openDay(admin.ctx, date, { location: 'online' })
    let appt
    try {
      const spec = await specialtyBySlug(api)
      const slot = (await getSlots(api, spec.id, date))[0]
      const stamp = Date.now()
      const known = `recover.${stamp}@example.com`
      const unknown = `naoexiste.${stamp}@example.com`
      appt = await bookViaApi(api, {
        specialtyId: spec.id,
        date,
        start: slot.start,
        type: 'online',
        client_email: known,
      })

      // API: corpo idêntico nos dois casos.
      const a = await api.post('/api/bookings/recover', { data: { email: known } })
      const b = await api.post('/api/bookings/recover', { data: { email: unknown } })
      expect(a.status()).toBe(200)
      expect(b.status()).toBe(200)
      expect(await a.json()).toEqual(await b.json())

      // UI: o paciente vê a mesma confirmação nos dois casos.
      const messages = []
      for (const email of [known, unknown]) {
        await page.goto('/')
        await page.locator('#agendamento').scrollIntoViewIfNeeded()
        await page.getByRole('button', { name: /Quero reagendar/ }).click()
        await page.locator('#rc-email').fill(email)
        await page.getByRole('button', { name: 'Enviar link' }).click()
        const done = page.locator('.bk-morph__done')
        await expect(done).toBeVisible()
        messages.push((await done.textContent()).trim())
      }
      expect(messages[0]).toBe(messages[1])
      expect(messages[0]).toContain('Se houver uma consulta futura com esse e-mail')
    } finally {
      if (appt) await admin.ctx.patch(`/api/admin/appointments/${appt.id}`, { data: { status: 'cancelled' } })
      await cleanup()
    }
  })

  // ---- escolha do novo horário ----

  const chipName = (date) => {
    const [, m, d] = parts(date)
    return new RegExp(`^\\D+${d} ${MONTHS_SHORT[m - 1]}$`)
  }
  const dayChip = (card, date) => card.getByRole('button', { name: chipName(date) })
  const timeChips = (card) => card.getByRole('button', { name: /^\d{2}:\d{2}$/ })

  async function openReschedule(page, token) {
    await page.goto(`/?manage=${token}`)
    const card = page.locator('.manage-card')
    await card.getByRole('button', { name: 'Reagendar' }).click()
    await expect(card.getByText('Escolha um novo horário')).toBeVisible()
    return card
  }

  /** Abre `location` só em `date` (a vigência dura um único dia). */
  async function openOnly(date, location = 'online') {
    const period = await createPeriod(admin.ctx, date, date)
    await createRule(admin.ctx, {
      period_id: period.id,
      weekday: backendWeekday(date),
      start_time: '09:00:00',
      end_time: '12:00:00',
      location,
    })
    return period
  }

  const removeAppointment = (appt) => admin.ctx.delete(`/api/admin/appointments/${appt.id}`)

  test('reagendar mostra só os horários da modalidade da consulta, sem repetir', async ({ page }) => {
    const date = futureDate(4)
    const otherModalityDate = futureDate(5)
    // Presencial que também atende online: cada horário existe nas duas modalidades.
    await openDay(admin.ctx, date, {
      location: 'presencial_rj',
      start_time: '09:00:00',
      end_time: '11:00:00',
      also_online: true,
    })
    // Mesma vigência seria a vencedora; esta, de um dia só, abre apenas presencial.
    await openOnly(otherModalityDate, 'presencial_rj')
    const spec = await specialtyBySlug(api)
    const appt = await bookViaApi(api, { specialtyId: spec.id, date, start: '09:00:00', type: 'online' })
    try {
      const card = await openReschedule(page, appt.token)
      await expect(dayChip(card, date)).toBeEnabled()
      await expect(dayChip(card, otherModalityDate)).toBeDisabled()

      await dayChip(card, date).click()
      await expect(timeChips(card)).toHaveText(['09:00', '10:00'])
      await card.getByRole('button', { name: '10:00', exact: true }).click()
      await expect(card.locator('.booking-chip.is-selected', { hasText: '10:00' })).toHaveCount(1)
      await card.getByRole('button', { name: 'Confirmar novo horário' }).click()
      await expect(card.getByText('Sua consulta foi reagendada com sucesso.')).toBeVisible()
    } finally {
      await removeAppointment(appt)
    }
  })

  test('consulta presencial em Brasília continua podendo ser reagendada', async ({ page }) => {
    const date = futureDate(4)
    await openDay(admin.ctx, date, { location: 'presencial_bsb' })
    const spec = await specialtyBySlug(api)
    const appt = await bookViaApi(api, { specialtyId: spec.id, date, start: '09:00:00' })
    try {
      const card = await openReschedule(page, appt.token)
      await dayChip(card, date).click()
      await card.getByRole('button', { name: '11:00', exact: true }).click()
      await card.getByRole('button', { name: 'Confirmar novo horário' }).click()
      await expect(card.getByText('Sua consulta foi reagendada com sucesso.')).toBeVisible()
    } finally {
      await removeAppointment(appt)
    }
  })

  test('horário perdido ao reagendar: o aviso continua visível depois de recarregar', async ({
    page,
  }) => {
    const date = futureDate(4)
    await openDay(admin.ctx, date, { location: 'online' })
    const spec = await specialtyBySlug(api)
    const appt = await bookViaApi(api, { specialtyId: spec.id, date, start: '09:00:00', type: 'online' })
    let rival
    try {
      const card = await openReschedule(page, appt.token)
      await dayChip(card, date).click()
      await card.getByRole('button', { name: '10:00', exact: true }).click()
      rival = await bookViaApi(api, { specialtyId: spec.id, date, start: '10:00:00', type: 'online' })

      // Segura a recarga para ver o aviso durante e depois dela.
      let release
      const gate = new Promise((resolve) => (release = resolve))
      await page.route('**/api/bookings/manage/*/slots**', async (route) => {
        await gate
        await route.continue()
      })
      await card.getByRole('button', { name: 'Confirmar novo horário' }).click()
      const warning = card.getByText('Esse horário acabou de ser reservado. Escolha outro.')
      await expect(card.getByText('Carregando horários...')).toBeVisible()
      await expect(warning).toBeVisible()
      release()

      await dayChip(card, date).click()
      await expect(timeChips(card)).toHaveText(['09:00', '11:00'])
      await expect(warning).toBeVisible()
    } finally {
      await removeAppointment(appt)
      if (rival) await removeAppointment(rival)
    }
  })

  test('reagendar alcança toda a antecedência configurada, em consultas de até 31 dias', async ({
    page,
  }) => {
    const near = futureDate(3)
    const far = futureDate(100)
    await openOnly(near)
    await openOnly(far)
    await setSettings(admin.ctx, { max_booking_advance_days: 120 })
    const spec = await specialtyBySlug(api)
    const appt = await bookViaApi(api, { specialtyId: spec.id, date: near, start: '09:00:00', type: 'online' })
    const ranges = []
    page.on('request', (r) => {
      const url = new URL(r.url())
      if (!url.pathname.endsWith('/slots')) return
      const [from, to] = ['date_from', 'date_to'].map((k) => Date.parse(url.searchParams.get(k)))
      ranges.push((to - from) / 86_400_000 + 1)
    })
    try {
      const card = await openReschedule(page, appt.token)
      await expect(dayChip(card, near)).toBeEnabled()
      await expect(card.getByRole('button', { name: 'Datas anteriores' })).toBeDisabled()

      // Pula direto para a próxima página com vaga e consegue voltar.
      await card.getByRole('button', { name: 'Próximas datas' }).click()
      await expect(dayChip(card, far)).toBeEnabled()
      await card.getByRole('button', { name: 'Datas anteriores' }).click()
      await expect(dayChip(card, near)).toBeEnabled()
      await card.getByRole('button', { name: 'Próximas datas' }).click()

      await dayChip(card, far).click()
      await card.getByRole('button', { name: '10:00', exact: true }).click()
      await card.getByRole('button', { name: 'Confirmar novo horário' }).click()
      await expect(card.getByText('Sua consulta foi reagendada com sucesso.')).toBeVisible()
      expect((await (await api.get(`/api/bookings/manage/${appt.token}`)).json()).date).toBe(far)
      expect(Math.max(...ranges)).toBeLessThanOrEqual(31)
    } finally {
      await removeAppointment(appt)
    }
  })

  test('sem vaga no prazo: a tela informa a antecedência configurada', async ({ page }) => {
    const date = futureDate(3)
    const period = await openOnly(date)
    const spec = await specialtyBySlug(api)
    const appt = await bookViaApi(api, { specialtyId: spec.id, date, start: '09:00:00', type: 'online' })
    try {
      await admin.ctx.delete(`/api/admin/availability/periods/${period.id}`)
      await setSettings(admin.ctx, { max_booking_advance_days: 45 })
      const card = await openReschedule(page, appt.token)
      await expect(card.getByText('Sem horários disponíveis nos próximos 45 dias.')).toBeVisible()
      await expect(card.getByRole('button', { name: 'Próximas datas' })).toHaveCount(0)
    } finally {
      await removeAppointment(appt)
    }
  })
})
