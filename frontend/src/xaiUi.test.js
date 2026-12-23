import assert from 'node:assert/strict'
import { after, before, describe, it } from 'node:test'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { createServer } from 'vite'

const frontendRoot = fileURLToPath(new URL('..', import.meta.url))
const prediction = {
  prediction: '1',
  probability: 0.8,
  sample_id: 'sample-001',
  class_probabilities: { '0': 0.2, '1': 0.8 },
}
const model = {
  name: 'gse7390',
  display_name: 'GSE7390',
  predicts: 'estrogen_receptor_status',
  predicts_label: 'Estrogen receptor status',
  ready: true,
  classes: ['0', '1'],
  label_meanings: { '0': 'ER-negative', '1': 'ER-positive' },
}
const explanation = {
  model_name: 'gse7390',
  prediction: '1',
  prediction_label: 'ER-positive',
  explained_class: '1',
  explained_class_label: 'ER-positive',
  class_probabilities: { '0': 0.2, '1': 0.8 },
  output: 'calibrated_class_probability',
  base_value: 0.4,
  predicted_output: 0.8,
  summary: 'The model predicts ER-positive. The strongest SHAP contributions toward this class came from TP53 and probe-negative.',
  drivers: [
    {
      feature_id: 'probe-positive',
      gene_symbol: 'TP53',
      raw_input_value: 4.2,
      model_input_value: 0.7,
      expression_level: 'about typical',
      direction: 'toward_explained_class',
      shap_value: 0.3,
      relative_influence_percent: 75,
    },
    {
      feature_id: 'probe-negative',
      raw_input_value: 1.8,
      model_input_value: -0.2,
      expression_level: 'about typical',
      direction: 'away_from_explained_class',
      shap_value: -0.1,
      relative_influence_percent: 25,
    },
    ...Array.from({ length: 6 }, (_, index) => ({
      feature_id: `probe-other-${index + 1}`,
      raw_input_value: 2,
      model_input_value: 0.1,
      expression_level: 'about typical',
      direction: 'toward_explained_class',
      shap_value: 0.033,
    })),
  ],
  features: [
    { feature_id: 'probe-positive', gene_symbol: 'TP53', raw_input_value: 4.2, model_input_value: 0.7, expression_level: 'about typical', direction: 'toward_explained_class', relative_influence_percent: 75, shap_value: 0.3 },
    { feature_id: 'probe-negative', raw_input_value: 1.8, model_input_value: -0.2, expression_level: 'about typical', direction: 'away_from_explained_class', relative_influence_percent: 25, shap_value: -0.1 },
    ...Array.from({ length: 6 }, (_, index) => ({
      feature_id: `probe-other-${index + 1}`,
      raw_input_value: 2,
      model_input_value: 0.1,
      expression_level: 'about typical',
      direction: 'toward_explained_class',
      shap_value: 0.033,
      relative_influence_percent: 1,
    })),
    { feature_id: 'probe-remainder', raw_input_value: 2, model_input_value: 0.1, expression_level: 'about typical', direction: 'toward_explained_class', shap_value: 0.002 },
  ],
  metadata: {
    method: 'shap_permutation',
    explained_feature_space: 'selected_standardized_features',
    background_samples: 50,
    max_evals: 1000,
    additivity_residual: 0,
    additivity_tolerance: 0.01,
    additivity_verified: true,
    preprocessing_scope_note: 'Selected-feature-space explanation only.',
  },
}

let vite
let Results
let AnalysisReviewDialog
let AnalysisLoadingOverlay
let PredictionExplanationPage
let DnaLoader
let Header
let ModelSelector
let JsonTab
let CelTab
let isSupportedCelFilename
let ModelDetails
let CsvTab

before(async () => {
  vite = await createServer({
    root: frontendRoot,
    configFile: `${frontendRoot}/vite.config.js`,
    server: { middlewareMode: true },
    appType: 'custom',
  })
  Results = (await vite.ssrLoadModule('/src/components/Results.jsx')).default
  AnalysisReviewDialog = (await vite.ssrLoadModule('/src/components/AnalysisReviewDialog.jsx')).default
  AnalysisLoadingOverlay = (await vite.ssrLoadModule('/src/components/AnalysisLoadingOverlay.jsx')).default
  PredictionExplanationPage = (await vite.ssrLoadModule('/src/components/PredictionExplanationPage.jsx')).default
  DnaLoader = (await vite.ssrLoadModule('/src/components/ui/DnaLoader.jsx')).default
  Header = (await vite.ssrLoadModule('/src/components/Header.jsx')).default
  ModelSelector = (await vite.ssrLoadModule('/src/components/ModelSelector.jsx')).default
  ModelDetails = (await vite.ssrLoadModule('/src/components/ModelDetails.jsx')).default
  JsonTab = (await vite.ssrLoadModule('/src/components/JsonTab.jsx')).default
  const celTabModule = await vite.ssrLoadModule('/src/components/CelTab.jsx')
  CelTab = celTabModule.default
  isSupportedCelFilename = celTabModule.isSupportedCelFilename
  CsvTab = (await vite.ssrLoadModule('/src/components/CsvTab.jsx')).default
})

after(async () => {
  await vite?.close()
})

function renderResults(overrides = {}) {
  return renderToStaticMarkup(
    React.createElement(Results, {
      jsonResult: prediction,
      csvResult: null,
      model,
      onExplain: () => {},
      explaining: false,
      explanation: null,
      explanationError: '',
      ...overrides,
    }),
  )
}

describe('SHAP explanation UI', () => {
  it('shows an explicit explain action after a single-sample prediction', () => {
    const markup = renderResults()
    assert.match(markup, /Understand result/)
    assert.match(markup, /How strongly does the system support this result\?/) 
    assert.match(markup, /Patient ID:.*sample-001/)
    assert.doesNotMatch(markup, /Show technical details/)
  })

  it('renders a GSE2034 explanation with its own model and class labels', () => {
    const gse2034Model = {
      ...model,
      name: 'gse2034',
      display_name: 'GSE2034',
      predicts: 'relapse',
      predicts_label: 'Disease relapse',
      label_meanings: { '0': 'No relapse (False)', '1': 'Relapse (True)' },
    }
    const gse2034Explanation = {
      ...explanation,
      model_name: 'gse2034',
      explained_class_label: 'Relapse (True)',
    }
    const markup = renderResults({ model: gse2034Model, explanation: gse2034Explanation })

    assert.match(markup, /Relapse \(True\)/)
  })

  it('does not show an Explain action without a valid single prediction', () => {
    const markup = renderResults({ jsonResult: null })
    assert.doesNotMatch(markup, /Understand result/)
  })

  it('shows an accessible loading state without removing the prediction', () => {
    const markup = renderResults({ explaining: true })
    assert.match(markup, /Loading explanation/)
    assert.match(markup, /Reviewing the gene activity patterns that influenced this result/)
    assert.match(markup, /dna-loader--small/)
    assert.match(markup, /Model confidence/)
  })

  it('keeps question-first plain-language guidance while exposing technical details in the researcher section', () => {
    const markup = renderResults({ explanation })
    assert.match(markup, /What influenced this result\?/) 
    assert.match(markup, /Gene activity patterns/)
    assert.match(markup, /Technical explanation for researchers/)
    assert.match(markup, /Technical details/)
    assert.match(markup, /TP53/)
    assert.doesNotMatch(markup, /Cumulative SHAP waterfall/)
    assert.doesNotMatch(markup, /Understand result/)
  })

  it('shows an explanation error while keeping the prediction available', () => {
    const markup = renderResults({ explanationError: 'Reference data unavailable.', explaining: true })
    assert.match(markup, /We couldn&#x27;t load this explanation\./)
    assert.match(markup, /Reference data unavailable/)
    assert.match(markup, /Retrying/)
    assert.match(markup, /dna-loader--small/)
    assert.match(markup, /Model confidence/)
  })

  it('shows honest empty states when explanation probabilities and baseline are missing', () => {
    const incompleteExplanation = {
      ...explanation,
      class_probabilities: { '0': null, '1': null },
      base_value: null,
      predicted_output: null,
      drivers: [],
      features: [],
    }
    const markup = renderResults({ explanation: incompleteExplanation })

    assert.match(markup, /Model confidence/)
    assert.match(markup, /No valid gene activity patterns returned/)
    assert.doesNotMatch(markup, /Cumulative SHAP waterfall/)
    assert.doesNotMatch(markup, /Reference-background baseline.*0\.0%/)
  })

  it('keeps batch results outside the single-sample explanation flow', () => {
    const markup = renderResults({ jsonResult: null, csvResult: { samples_processed: 0, results: [] } })
    assert.doesNotMatch(markup, /Understand result/)
  })

  it('offers an explanation action for every batch result, including later samples', () => {
    const results = Array.from({ length: 12 }, (_, sample_index) => ({
      sample_index,
      prediction: sample_index % 2 ? '1' : '0',
      probability: 0.75,
      class_probabilities: { '0': 0.25, '1': 0.75 },
    }))
    const markup = renderResults({
      jsonResult: null,
      csvResult: { samples_processed: results.length, filename: 'patients.csv', results },
    })

    assert.equal((markup.match(/aria-label="Understand result for /g) || []).length, results.length)
    assert.match(markup, /aria-label="Understand result for Patient 11"/)
    assert.doesNotMatch(markup, /showing the first 10/)
  })

  it('shows selected sample prediction details, explanation, and an accessible back action', () => {
    const row = {
      sample_index: 4,
      prediction: '1',
      probability: 0.8,
      class_probabilities: { '0': 0.2, '1': 0.8 },
    }
    const markup = renderResults({
      jsonResult: null,
      csvResult: { samples_processed: 1, filename: 'patients.csv', results: [row] },
      selectedBatchRow: row,
      explanation,
    })

    assert.match(markup, /Prediction details/)
    assert.match(markup, /Patient 4/)
    assert.match(markup, /Model confidence/)
    assert.match(markup, /The strongest gene activity patterns supporting this result/)
    assert.match(markup, /Technical details/)
    assert.match(markup, /Back to results/)
  })

  it('keeps selected batch predictions visible during explanation loading and errors', () => {
    const row = {
      sample_index: 0,
      prediction: '1',
      probability: 0.8,
      class_probabilities: { '0': 0.2, '1': 0.8 },
    }
    const loadingMarkup = renderResults({
      jsonResult: null,
      csvResult: { samples_processed: 1, filename: 'patients.csv', results: [row] },
      selectedBatchRow: row,
      explaining: true,
    })
    const errorMarkup = renderResults({
      jsonResult: null,
      csvResult: { samples_processed: 1, filename: 'patients.csv', results: [row] },
      selectedBatchRow: row,
      explanationError: 'Source mapping unavailable.',
    })

    assert.match(loadingMarkup, /Reviewing the gene activity patterns that influenced this result/)
    assert.match(loadingMarkup, /ER-negative/)
    assert.match(errorMarkup, /We couldn&#x27;t load this explanation\./)
    assert.match(errorMarkup, /Source mapping unavailable/)
    assert.match(errorMarkup, /Try again/)
  })
})

describe('analysis workflow surfaces', () => {
  it('uses the DNA loader for API/model discovery and both prediction buttons', () => {
    const header = renderToStaticMarkup(
      React.createElement(Header, { apiStatus: 'loading', model: null, workflowStep: 'start' }),
    )
    const selector = renderToStaticMarkup(
      React.createElement(ModelSelector, {
        models: [],
        selectedModel: '',
        onChange: () => {},
        loading: true,
        disabled: false,
      }),
    )
    const jsonTab = renderToStaticMarkup(
      React.createElement(JsonTab, {
        value: '[]',
        onChange: () => {},
        sampleId: '',
        onSampleIdChange: () => {},
        onSubmit: () => {},
        loading: true,
        disabled: false,
        model,
      }),
    )
    const csvTab = renderToStaticMarkup(
      React.createElement(CsvTab, {
        file: null,
        onFileChange: () => {},
        isDragging: false,
        onDragState: () => {},
        onSubmit: () => {},
        loading: true,
        disabled: false,
        model,
      }),
    )

    assert.match(header, /Checking API connection/)
    assert.match(selector, /Loading questions/)
    assert.match(jsonTab, /Reviewing patient data/)
    assert.match(csvTab, /Reviewing patient data/)
    for (const markup of [header, selector, jsonTab, csvTab]) {
      assert.match(markup, /dna-loader--small/)
      assert.doesNotMatch(markup, /animate-spin/)
    }
  })

  it('renders the reusable accessible DNA loader with twelve decorative rungs', () => {
    const markup = renderToStaticMarkup(
      React.createElement(DnaLoader, { size: 'small', label: 'Loading models' }),
    )

    assert.match(markup, /role="status"/)
    assert.match(markup, /Loading models/)
    assert.equal((markup.match(/dna-loader__rung/g) || []).length, 12)
  })

  it('renders review metadata without exposing the full input', () => {
    const markup = renderToStaticMarkup(
      React.createElement(AnalysisReviewDialog, {
        model,
        mode: 'csv',
        file: { name: 'patients.csv' },
        onCancel: () => {},
        onConfirm: () => {},
      }),
    )
    assert.match(markup, /Review patient data/)
    assert.match(markup, /patients\.csv/)
    assert.match(markup, /File type/)
    assert.match(markup, /Continue/)
    assert.doesNotMatch(markup, /expression map|feature_id/) 
  })

  it('renders truthful indeterminate analysis progress', () => {
    const markup = renderToStaticMarkup(
      React.createElement(AnalysisLoadingOverlay, { mode: 'json' }),
    )
    assert.match(markup, /Running analysis/)
    assert.match(markup, /Sending patient data/)
    assert.match(markup, /Running the model/)
    assert.match(markup, /dna-loader--large/)
    assert.doesNotMatch(markup, /dna-loader--small/)
    assert.match(markup, /indeterminate-bar/)
    assert.doesNotMatch(markup, /animate-spin/)
    // Without real upload byte counts there is no percentage, and nothing is shown as done.
    assert.doesNotMatch(markup, /\d+%/)
    assert.doesNotMatch(markup, /text-emerald-700/)
  })

  it('shows CEL server processing only after the upload has been sent', () => {
    const uploading = renderToStaticMarkup(
      React.createElement(AnalysisLoadingOverlay, { mode: 'cel', progress: { phase: 'uploading', loaded: 512, total: 1024 } }),
    )
    assert.match(uploading, /Uploading patient data/)
    assert.match(uploading, /50% sent/)
    assert.doesNotMatch(uploading, /text-emerald-700/)

    const processing = renderToStaticMarkup(
      React.createElement(AnalysisLoadingOverlay, { mode: 'cel', progress: { phase: 'processing', loaded: 1024, total: 1024 } }),
    )
    assert.match(processing, /Preprocessing the CEL file \(MAS5\) and running the model/)
    assert.equal((processing.match(/text-emerald-700/g) || []).length, 1)
    assert.doesNotMatch(processing, /% sent/)
  })

  it('renders the dedicated explanation page and preserves an unavailable state', () => {
    const markup = renderToStaticMarkup(
      React.createElement(PredictionExplanationPage, {
        prediction,
        model,
        explanation: null,
        loading: true,
        error: '',
        onRetry: () => {},
        onBack: () => {},
      }),
    )
    assert.match(markup, /Understanding this patient&#x27;s result|Understanding this patient's result/)
    assert.match(markup, /sample-001/)
    assert.match(markup, /How strongly does the system support this result\?/) 
    assert.match(markup, /Loading explanation/)
    assert.match(markup, /dna-loader--small/)

    const unavailable = renderToStaticMarkup(
      React.createElement(PredictionExplanationPage, {
        prediction: null,
        model,
        explanation: null,
        loading: false,
        error: '',
        onRetry: () => {},
        onBack: () => {},
      }),
    )
    assert.match(unavailable, /No prediction available/)
    assert.match(unavailable, /Back to analysis/)
  })

  it('renders a CEL upload panel for single-patient entry and keeps CSV upload separate', async () => {
    const celMarkup = renderToStaticMarkup(
      React.createElement(CelTab, {
        file: null,
        onFileChange: () => {},
        isDragging: false,
        onDragState: () => {},
        onSubmit: () => {},
        loading: false,
        disabled: false,
        model,
      }),
    )
    const csvMarkup = renderToStaticMarkup(
      React.createElement(CsvTab, {
        file: null,
        onFileChange: () => {},
        isDragging: false,
        onDragState: () => {},
        onSubmit: () => {},
        loading: false,
        disabled: false,
        model,
      }),
    )

    assert.match(celMarkup, /Affymetrix CEL file/)
    assert.match(celMarkup, /accept="\.cel,\.CEL,\.Cel,\.cel\.gz,\.CEL\.gz,\.Cel\.gz"/)
    assert.match(celMarkup, /\.CEL and \.CEL\.gz \(any capitalization\)/)
    assert.match(csvMarkup, /CSV or TSV/)
  })

  it('accepts CEL and CEL.gz extensions in any capitalization', () => {
    for (const filename of ['sample.cel', 'sample.CEL', 'sample.Cel', 'sample.cel.gz', 'sample.CEL.gz', 'sample.Cel.gz']) {
      assert.equal(isSupportedCelFilename(filename), true, filename)
    }
    assert.equal(isSupportedCelFilename('sample.cel.txt'), false)
  })
})

describe('models with other classes and inputs', () => {
  const stomach = {
    name: 'gse62254_stad_v1',
    cancer_type: 'stomach',
    cancer_label: 'Stomach',
    predicts: 'stomach_molecular_subtype',
    predicts_label: 'Stomach cancer molecular subtype',
    question: 'Which molecular subtype is this stomach cancer?',
    ready: true,
    classes: ['0', '1', '2', '3'],
    label_meanings: { 0: 'MSI', 1: 'MSS/EMT', 2: 'MSS/TP53+', 3: 'MSS/TP53-' },
    chip: { platform: 'GPL570', name: 'Affymetrix HG-U133 Plus 2.0' },
    expression_scale: 'log2 RMA expression',
    accepted_inputs: ['csv', 'tsv'],
    max_patients: 91,
    max_upload_bytes: 50 * 1024 * 1024,
    scores: { method: 'cross-validation', metrics: [{ name: 'Macro AUC', value: 0.919 }] },
    limitations: ['Weakest at recognising MSS/TP53+.'],
    status_label: 'Candidate, not independently validated',
    explanations_available: true,
  }
  const result = { prediction: '2', probability: 0.55, class_probabilities: { 0: 0.1, 1: 0.15, 2: 0.55, 3: 0.2 } }
  const page = (overrides) => renderToStaticMarkup(React.createElement(PredictionExplanationPage, {
    prediction: result, model: stomach, explanation: null, loading: false, error: '', onRetry: () => {}, onBack: () => {}, ...overrides,
  }))

  it('shows the subtype and all four probabilities without a two-class alternative', () => {
    for (const markup of [renderResults({ jsonResult: result, model: stomach }), page()]) {
      for (const text of ['MSI', 'MSS/EMT', 'MSS/TP53+', 'MSS/TP53-', '10.0%', '15.0%', '55.0%', '20.0%', 'Research use only']) {
        assert.ok(markup.includes(text), text)
      }
      assert.doesNotMatch(markup, /Alternative result|[Rr]elapse|ER-|breast/)
    }
    assert.ok(page().includes('MSS/TP53+ predicted'))
  })

  it('shows four batch counts', () => {
    const markup = renderResults({ jsonResult: null, model: stomach, csvResult: { filename: 'a.csv', results: [{ ...result, sample_index: 0 }] } })
    for (const label of Object.values(stomach.label_meanings)) assert.ok(markup.includes(`${label} predicted`), label)
  })

  it('shows an unknown class as unrecognised everywhere', () => {
    const unknown = { prediction: '8', probability: 1, class_probabilities: { 8: 1 } }
    for (const candidate of [stomach, model]) {
      assert.match(renderResults({ jsonResult: unknown, model: candidate }), /Unrecognised result/)
      const markup = page({ prediction: unknown, model: candidate })
      assert.match(markup, /Unrecognised result/)
      assert.doesNotMatch(markup, /[Rr]elapse|ER-|MSI/)
    }
  })

  it('says when explanations are not available and offers no explain action', () => {
    const without = { ...stomach, explanations_available: false }
    const batch = { filename: 'a.csv', results: [{ ...result, sample_index: 0 }] }
    for (const markup of [
      renderResults({ jsonResult: result, model: without }),
      renderResults({ jsonResult: null, csvResult: batch, model: without }),
    ]) {
      assert.match(markup, /Explanation not available for this model/)
      assert.doesNotMatch(markup, /aria-label="Understand result for|<\/svg>Understand result/)
    }
  })

  it('shows requirements, scores, limitation and status of a candidate model', () => {
    const markup = renderToStaticMarkup(React.createElement(ModelDetails, { model: stomach }))
    for (const text of ['GPL570', 'log2 RMA expression', 'CSV, TSV', '91', '0.919', 'Weakest at recognising', 'Candidate, not independently validated']) {
      assert.ok(markup.includes(text), text)
    }
    assert.doesNotMatch(markup, /\.CEL/)
  })

  it('builds cancer types and questions from the API', () => {
    const breast = { ...model, cancer_type: 'breast', cancer_label: 'Breast', question: 'ER question?' }
    const render = (selectedModel) => renderToStaticMarkup(React.createElement(ModelSelector, {
      models: [breast, stomach], selectedModel, onChange: () => {}, loading: false, disabled: false,
    }))
    assert.match(render(''), /Breast/)
    assert.match(render(''), /Stomach/)
    assert.doesNotMatch(render(''), /ER question|Which molecular/)
    assert.match(render(stomach.name), /Which molecular subtype/)
    assert.doesNotMatch(render(stomach.name), /ER question/)
  })

  it('uses MicroAI as the product name', () => {
    const markup = renderToStaticMarkup(React.createElement(Header, { apiStatus: 'ok', model: stomach, workflowStep: 'input' }))
    assert.match(markup, /MicroAI/)
    assert.doesNotMatch(markup, /Breast Cancer Insights/)
  })
})
