import { useState } from 'react'
import { ArrowRight, CheckCircle2 } from 'lucide-react'
import { groupByCancer } from '../interpret'
import DnaLoader from './ui/DnaLoader'

export default function ModelSelector({
  models,
  selectedModel,
  onChange,
  loading,
  disabled,
}) {
  const [chosenCancer, setChosenCancer] = useState(null)
  const groups = groupByCancer(models)
  const selected = models.find((model) => model.name === selectedModel)
  const activeCancer = chosenCancer ?? selected?.cancer_type ?? (groups.length === 1 ? groups[0].id : null)
  const cards = groups.find((group) => group.id === activeCancer)?.models || []

  function chooseCancer(id) {
    setChosenCancer(id)
    // A question from another cancer type must not stay selected.
    if (selected && selected.cancer_type !== id) onChange('')
  }

  return (
    <section className="surface-panel p-6">
      <div className="mb-5">
        <p className="eyebrow">01 / Choose a cancer type and question</p>
        <h3 className="mt-2 text-2xl font-semibold text-slate-950">What would you like to find out?</h3>
      </div>

      {loading ? (
        <div className="flex items-center gap-3 rounded-lg border border-slate-200 bg-slate-50 p-4 text-sm text-slate-600">
          <DnaLoader size="small" label="Loading available questions" />
          <span>Loading questions...</span>
        </div>
      ) : (
        <>
        <fieldset className="mb-6">
          <legend className="meta-label mb-2">Cancer type</legend>
          <div className="flex flex-wrap gap-3">
            {groups.map((group) => (
              <button
                key={group.id}
                type="button"
                aria-pressed={group.id === activeCancer}
                disabled={disabled}
                onClick={() => chooseCancer(group.id)}
                className={`rounded-lg border px-4 py-2 text-sm font-semibold transition ${group.id === activeCancer ? 'border-[#123b5d] bg-[#f2f7fb] text-[#123b5d]' : 'border-slate-300 bg-white text-slate-700 hover:border-[#2f7b78]'}`}
              >
                {group.label}
              </button>
            ))}
          </div>
        </fieldset>
        {!activeCancer && groups.length > 0 && <p className="text-sm text-slate-600">Choose a cancer type to see its questions.</p>}
        <div className="grid gap-4 md:grid-cols-2">
          {cards.map((card) => {
            const isSelected = selectedModel === card.name
            return (
              <button
                key={card.name}
                type="button"
                onClick={() => onChange(card.name)}
                disabled={disabled}
                className={`group rounded-2xl border p-5 text-left transition ${isSelected ? 'border-[#123b5d] bg-[#f2f7fb] shadow-sm' : 'border-slate-200 bg-white hover:border-[#2f7b78] hover:bg-slate-50'}`}
              >
                <div className="flex items-start justify-between gap-3">
                  <div>
                    <p className="text-xl font-semibold text-slate-950">{card.predicts_label || card.display_name || card.name}</p>
                    <p className="mt-3 text-base font-medium text-slate-700">{card.question}</p>
                  </div>
                  {isSelected && <CheckCircle2 className="h-5 w-5 shrink-0 text-[#123b5d]" />}
                </div>
                <p className="mt-3 text-sm leading-6 text-slate-600">{card.description}</p>
                {card.status_label && <p className="mt-3 text-xs font-semibold text-slate-700">{card.status_label}</p>}
                <span className="mt-5 inline-flex items-center gap-2 text-sm font-semibold text-[#123b5d]">
                  Select this question
                  <ArrowRight className="h-4 w-4 transition group-hover:translate-x-0.5" />
                </span>
              </button>
            )
          })}
        </div>
        </>
      )}

      {selected && (
        <div className="mt-5 rounded-lg border border-slate-200 bg-slate-50 p-4 text-sm text-slate-700">
          <span className="font-semibold text-slate-900">Selected question:</span> {selected.predicts_label || selected.display_name || selected.name}
        </div>
      )}
    </section>
  )
}
