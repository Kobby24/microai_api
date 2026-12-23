import { formatGeneCount } from '../interpret'

function inputNames(inputs) {
  const names = { cel: '.CEL / .CEL.gz (one patient)', csv: 'CSV', tsv: 'TSV' }
  return (inputs || []).map((input) => names[input] || input).join(', ')
}

function Item({ label, children }) {
  if (!children) return null
  return (
    <div>
      <dt className="meta-label">{label}</dt>
      <dd className="mt-1 text-sm leading-6 text-slate-800">{children}</dd>
    </div>
  )
}

export default function ModelDetails({ model }) {
  if (!model?.chip) return null
  const metrics = model.scores?.metrics || []
  const maxMegabytes = Number(model.max_upload_bytes) / 1024 ** 2

  return (
    <section className="mt-4 rounded-xl border border-slate-200 bg-white p-4" aria-label="Model details">
      {model.status_label && (
        <p className="mb-4 rounded-lg border border-slate-300 bg-slate-50 px-3 py-2 text-sm font-semibold text-slate-900">{model.status_label}</p>
      )}
      <dl className="grid gap-4 sm:grid-cols-2">
        <Item label="Required chip">{`${model.chip.name} (${model.chip.platform})`}</Item>
        <Item label="Data scale">{model.expression_scale}</Item>
        <Item label="Accepted files">{inputNames(model.accepted_inputs)}</Item>
        <Item label="Maximum patients per file">
          {model.max_patients ? `${formatGeneCount(model.max_patients)}${maxMegabytes ? ` (and ${Math.round(maxMegabytes)} MB)` : ''}` : null}
        </Item>
        <Item label="Trained on">{model.training}</Item>
        <Item label="Limitation">{(model.limitations || []).join(' ')}</Item>
      </dl>
      {metrics.length > 0 && (
        <div className="mt-4 border-t border-slate-200 pt-4">
          <p className="meta-label">Scores ({model.scores.method})</p>
          <ul className="mt-2 grid gap-x-6 gap-y-1 text-sm text-slate-800 sm:grid-cols-2">
            {metrics.map(({ name, value }) => (
              <li key={name} className="flex justify-between gap-3">
                <span>{name}</span><span className="font-mono tabular-nums">{Number(value).toFixed(3)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
      {model.cel_unavailable_reason && <p className="mt-4 text-sm leading-6 text-slate-600">{model.cel_unavailable_reason}</p>}
    </section>
  )
}
