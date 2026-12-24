import '../styles/agenda.css'

/** Aviso do painel; `toast` vem de `useToast`. */
export default function Toast({ toast }) {
  if (!toast) return null
  return (
    <div className={`ag-toast ag-toast--${toast.kind}`} role="status" aria-live="polite">
      {toast.message}
    </div>
  )
}
