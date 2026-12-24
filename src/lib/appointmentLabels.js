// Rótulos de modalidade e situação das consultas: a única tabela do painel.

/** `label` é o nome completo; `short`, só o lugar; `kind` + `place` são as duas linhas dos cartões. */
export const MODALITIES = {
  online: {
    label: 'Online',
    short: 'Online',
    kind: 'Online',
    place: 'Consulta por vídeo',
  },
  presencial_bsb: {
    label: 'Presencial — Brasília',
    short: 'Brasília',
    kind: 'Presencial',
    place: 'Brasília',
  },
  presencial_rj: {
    label: 'Presencial — Rio de Janeiro',
    short: 'Rio de Janeiro',
    kind: 'Presencial',
    place: 'Rio de Janeiro',
  },
}

/** Local de um horário novo. Brasília segue válida, mas o site não a oferece mais. */
export const DEFAULT_LOCATION = 'presencial_rj'

const STATUS_LABELS = {
  pending: 'Aguardando',
  confirmed: 'Confirmada',
  cancelled: 'Cancelada',
  completed: 'Realizada',
  no_show: 'Não compareceu',
}

export const modalityLabel = (value) => MODALITIES[value]?.label || value
export const statusLabel = (value) => STATUS_LABELS[value] || value
