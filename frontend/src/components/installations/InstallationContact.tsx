import { useState, type FormEvent } from 'react'
import { apiErrorText, installationsAPI } from '../../api/installations'
import type { Installation } from '../../types/installations'
import PhoneInput from '../common/PhoneInput'
import PhoneLink from '../common/PhoneLink'

type Contact = Pick<Installation, 'contact_name' | 'contact_phone'>

interface Props {
  installation: Installation
  editable: boolean
  onSaved: (updated: Installation) => void
}

export default function InstallationContact({ installation, editable, onSaved }: Props) {
  const [draft, setDraft] = useState<Contact | null>(null)
  const [saving, setSaving] = useState(false)
  const [error, setError] = useState('')
  const { contact_name, contact_phone } = installation

  if (!draft || !editable) {
    return (
      <>
        {contact_name || '—'}
        {contact_phone && <> · <PhoneLink phone={contact_phone} /></>}
        {editable && <button type="button" className="ml-3 text-primary-600 hover:underline"
          onClick={() => { setError(''); setDraft({ contact_name, contact_phone }) }}>
          Изменить контакты
        </button>}
      </>
    )
  }

  const save = async (event: FormEvent) => {
    event.preventDefault()
    if (saving) return
    const changes: Partial<Contact> = {}
    if (draft.contact_name.trim() !== contact_name) changes.contact_name = draft.contact_name.trim()
    if (draft.contact_phone !== contact_phone) changes.contact_phone = draft.contact_phone
    if (!Object.keys(changes).length) {
      setDraft(null)
      return
    }
    setSaving(true)
    setError('')
    try {
      onSaved(await installationsAPI.update(installation.id, changes))
      setDraft(null)
    } catch (err) {
      setError(apiErrorText(err, 'Не удалось сохранить контакты. Попробуйте ещё раз.'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <form onSubmit={save}>
      <fieldset disabled={saving} className="space-y-2">
        <label className="block">Имя контактного лица
          <input autoFocus maxLength={255} value={draft.contact_name}
            onChange={(e) => setDraft({ ...draft, contact_name: e.target.value })}
            className="block w-full rounded-lg border-gray-300 text-sm" />
        </label>
        <label className="block" htmlFor="installation-contact-phone">Телефон контактного лица</label>
        <PhoneInput id="installation-contact-phone" value={draft.contact_phone}
          onChange={(value) => setDraft({ ...draft, contact_phone: value })} />
        {error && <p role="alert" className="text-red-700">{error}</p>}
        <div className="flex items-center gap-3">
          <button type="submit" className="rounded-lg bg-primary-600 px-3 py-1.5 text-white">
            {saving ? 'Сохранение…' : 'Сохранить'}
          </button>
          <button type="button" onClick={() => setDraft(null)}>Отмена</button>
        </div>
      </fieldset>
    </form>
  )
}
