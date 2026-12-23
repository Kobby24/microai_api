export const UNRECOGNISED = 'Unrecognised result'

function humanize(value) {
  return String(value ?? '').replaceAll('_', ' ')
}

// Class labels come only from the API. A class the API does not name is reported as
// unrecognised, never mapped to a default class.
export function interpretClass(prediction, model) {
  const labels = model?.label_meanings || {}
  const key = String(prediction ?? '')
  const label = Object.hasOwn(labels, key) ? String(labels[key] ?? '') : ''
  return label.replace(/\s*\((True|False)\)/gi, '').trim() || UNRECOGNISED
}

export function predictedLabel(prediction, model) {
  const label = interpretClass(prediction, model)
  return label === UNRECOGNISED ? label : `${label} predicted`
}

// Class probabilities in the model's own class order.
export function orderedProbabilities(classProbabilities, model) {
  const probabilities = classProbabilities || {}
  const known = (model?.classes || []).filter((key) => Object.hasOwn(probabilities, key))
  const others = Object.keys(probabilities).filter((key) => !known.includes(key))
  return [...known, ...others].map((key) => [key, probabilities[key]])
}

export function groupByCancer(models) {
  const groups = new Map()
  for (const model of models || []) {
    const id = model.cancer_type || 'other'
    if (!groups.has(id)) groups.set(id, { id, label: model.cancer_label || 'Other', models: [] })
    groups.get(id).models.push(model)
  }
  return [...groups.values()]
}

export function acceptsCel(model) {
  // An API from before accepted_inputs existed only served models that take CEL files.
  return !model?.accepted_inputs || model.accepted_inputs.includes('cel')
}

export function formatGeneCount(count) {
  if (!Number.isFinite(Number(count))) return null
  return Number(count).toLocaleString()
}

export function interpretPrediction(prediction, model) {
  const raw = String(prediction ?? '')
  const classLabel = interpretClass(raw, model)
  const target = model?.predicts_label || humanize(model?.predicts) || 'Predicted class'
  return {
    target,
    classLabel,
    raw,
    summary: `Model prediction: ${classLabel}. This is not an independent clinical diagnosis.`,
  }
}

// One count per class, in model order, including classes nobody was assigned to.
export function summarizeBatch(results, model) {
  const classes = model?.classes || Object.keys(model?.label_meanings || {})
  const counts = {}
  for (const key of classes) counts[predictedLabel(key, model)] = 0
  for (const row of results || []) {
    const label = predictedLabel(row.prediction, model)
    counts[label] = (counts[label] || 0) + 1
  }
  return counts
}
