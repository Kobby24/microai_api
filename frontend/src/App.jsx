import { useEffect, useReducer, useRef, useState } from 'react'
import { Braces, FileSpreadsheet } from 'lucide-react'
import { API_BASE, cancelCelJob, createCelJob, explainJson, extractApiError, fetchCelJobResult, fetchHealth, fetchModel, fetchModels, isMissingCelJobRoute, predictCel, predictCsv, predictJson } from './api'
import { followCelJob } from './celJob'
import Header from './components/Header'
import ModelDetails from './components/ModelDetails'
import ModelSelector from './components/ModelSelector'
import ErrorBanner from './components/ErrorBanner'
import CelTab from './components/CelTab'
import CsvTab from './components/CsvTab'
import Results from './components/Results'
import AnalysisReviewDialog from './components/AnalysisReviewDialog'
import AnalysisLoadingOverlay from './components/AnalysisLoadingOverlay'
import PredictionExplanationPage from './components/PredictionExplanationPage'
import { batchSamplePayload, parseBatchExpressionText } from './batchFile'
import { parseExpressionInput } from './expressionInput'
import { canStartExplanation, explanationReducer, initialExplanationState } from './explanationState'
import { isExplanationForPrediction } from './xaiPresentation'
import { acceptsCel } from './interpret'
import { initialAnalysisProgress, progressFromUploadEvent, uploadPercent } from './analysisProgress'

export default function App() {
  const [models, setModels] = useState([])
  const [selectedModel, setSelectedModel] = useState('')
  const [apiStatus, setApiStatus] = useState('loading')
  const [modelsLoading, setModelsLoading] = useState(true)
  const [activeTab, setActiveTab] = useState('cel')
  const [jsonInput, setJsonInput] = useState('')
  const [sampleId, setSampleId] = useState('')
  const [celFile, setCelFile] = useState(null)
  const [csvFile, setCsvFile] = useState(null)
  const [isDragging, setIsDragging] = useState(false)
  const [loading, setLoading] = useState(false)
  const [analysisProgress, setAnalysisProgress] = useState(initialAnalysisProgress)
  const [error, setError] = useState('')
  const [workflowStep, setWorkflowStep] = useState('start')
  const [pendingMode, setPendingMode] = useState(null)
  const [reviewOpen, setReviewOpen] = useState(false)
  const [explanationView, setExplanationView] = useState(false)
  const [explanationTarget, setExplanationTarget] = useState(null)
  const [jsonResult, setJsonResult] = useState(null)
  const [csvResult, setCsvResult] = useState(null)
  const [jsonRequest, setJsonRequest] = useState(null)
  const [selectedBatchRow, setSelectedBatchRow] = useState(null)
  const [explanationState, dispatchExplanation] = useReducer(
    explanationReducer,
    initialExplanationState,
  )
  const patientDataSectionRef = useRef(null)
  const shouldScrollToPatientDataRef = useRef(false)
  const explanationRequestId = useRef(0)
  const explanationAbortController = useRef(null)
  const batchSourceRef = useRef(null)
  const batchRequestKeyRef = useRef(null)
  // The running CEL analysis job (id + event follower), so it can be cancelled.
  const celJobRef = useRef(null)

  useEffect(() => {
    let cancelled = false

    async function loadModels() {
      setModelsLoading(true)
      try {
        let loaded = []
        try {
          loaded = await fetchModels()
        } catch (err) {
          if (err.response?.status !== 404) throw err
          const health = await fetchHealth()
          loaded = (health.loaded_models || []).map((name) => ({
            name,
            display_name: name.toUpperCase(),
            predicts: '',
            predicts_label: '',
            expected_genes: null,
            feature_ids: null,
            ready: false,
            readiness_reason: 'The API did not provide a verified model schema.',
            label_meanings: {},
          }))
        }
        if (cancelled) return
        setModels(loaded)
        setApiStatus('ok')
        if (loaded.length === 1) {
          setSelectedModel(loaded[0].name)
        }
      } catch (err) {
        if (cancelled) return
        setModels([])
        setApiStatus('error')
        setError(extractApiError(err))
      } finally {
        if (!cancelled) setModelsLoading(false)
      }
    }

    loadModels()
    return () => {
      cancelled = true
    }
  }, [])

  // GET /models has no probe lists; the selected model's list is needed for checking
  // inputs and explanations in the browser.
  useEffect(() => {
    if (!selectedModel) return undefined
    let cancelled = false
    fetchModel(selectedModel)
      .then((details) => {
        if (cancelled) return
        setModels((current) => current.map((model) => (model.name === selectedModel ? { ...model, ...details } : model)))
      })
      .catch((err) => {
        if (!cancelled) setError(extractApiError(err))
      })
    return () => {
      cancelled = true
    }
  }, [selectedModel])

  function requireModel() {
    if (!selectedModel) {
      throw new Error('Select a model first.')
    }
  }

  function startAnalysisProgress(extra = {}) {
    setAnalysisProgress({ ...initialAnalysisProgress, ...extra })
    setLoading(true)
  }

  function handleUploadProgress(event) {
    const next = progressFromUploadEvent(event)
    // Upload events can fire every few milliseconds; re-render only when the shown
    // whole-percent value or the phase changes.
    setAnalysisProgress((previous) => (
      previous.phase === next.phase && uploadPercent(previous) === uploadPercent(next) ? previous : { ...previous, ...next }
    ))
  }

  function resetExplanation() {
    explanationRequestId.current += 1
    explanationAbortController.current?.abort()
    explanationAbortController.current = null
    batchRequestKeyRef.current = null
    dispatchExplanation({ type: 'reset' })
  }

  function resetBatchSelection() {
    setSelectedBatchRow(null)
    batchSourceRef.current = null
    batchRequestKeyRef.current = null
  }

  function handleJsonSubmit(event) {
    event.preventDefault()
    setError('')
    if (!selectedModel) {
      setError('Select a model first.')
      setWorkflowStep('model')
      return
    }
    try {
      if (!selectedMeta?.ready) throw new Error(selectedMeta?.readiness_reason || 'This model is not ready for predictions.')
      parseExpressionInput(jsonInput, selectedMeta.feature_ids)
    } catch (validationError) {
      setError(validationError.message)
      return
    }
    setPendingMode('json')
    setReviewOpen(true)
  }

  function handleCelSubmit(event) {
    event.preventDefault()
    setError('')
    if (!selectedModel) {
      setError('Select a model first.')
      setWorkflowStep('model')
      return
    }
    if (!celFile) {
      setError('Select a .CEL or .CEL.gz file first.')
      return
    }
    setPendingMode('cel')
    setReviewOpen(true)
  }

  async function runJsonPrediction() {
    setError('')
    setJsonResult(null)
    setCsvResult(null)
    setJsonRequest(null)
    resetBatchSelection()
    resetExplanation()

    try {
      requireModel()
      if (!selectedMeta?.ready) {
        throw new Error(selectedMeta?.readiness_reason || 'This model is not ready for predictions.')
      }
      const input = parseExpressionInput(jsonInput, selectedMeta.feature_ids)
      startAnalysisProgress()
      const result = await predictJson(selectedModel, input.expression, input.featureIds, sampleId, handleUploadProgress)
      setJsonResult(result)
      setJsonRequest({ ...input, sampleId: sampleId.trim() })
      return true
    } catch (err) {
      setError(err.response || err.request ? extractApiError(err) : err.message)
      return false
    } finally {
      setLoading(false)
    }
  }

  function handleCsvSubmit(event) {
    event.preventDefault()
    setError('')
    if (!selectedModel) {
      setError('Select a model first.')
      setWorkflowStep('model')
      return
    }
    if (!csvFile) {
      setError('Select a CSV or TSV file first.')
      return
    }
    setPendingMode('csv')
    setReviewOpen(true)
  }

  async function runCelPrediction() {
    setError('')
    setJsonResult(null)
    setCsvResult(null)
    setJsonRequest(null)
    resetBatchSelection()
    resetExplanation()

    try {
      requireModel()
      if (!selectedMeta?.ready) {
        throw new Error(selectedMeta?.readiness_reason || 'This model is not ready for predictions.')
      }
      if (!celFile) {
        throw new Error('Select a .CEL or .CEL.gz file first.')
      }
      const result = await runCelJob(selectedModel, celFile)
      if (!result) return false // cancelled by the user
      const patientId = result.sample_id || sampleId.trim()
      setJsonResult({ ...result, sample_id: patientId || null })
      setJsonRequest({
        expression: result.expression,
        featureIds: result.feature_ids,
        sampleId: patientId,
      })
      return true
    } catch (err) {
      setError(err.response || err.request ? extractApiError(err) : err.message)
      return false
    } finally {
      setLoading(false)
    }
  }

  // Uploads the CEL file as an analysis job and follows the backend's real processing
  // stages until the result is ready. Returns the /predict_cel-shaped result, or null
  // when the user cancelled. Falls back to the original single request when the API
  // predates CEL jobs.
  async function runCelJob(modelName, file) {
    startAnalysisProgress({ celJob: true, events: [] })
    let job
    try {
      job = await createCelJob(modelName, file, handleUploadProgress)
    } catch (err) {
      if (!isMissingCelJobRoute(err)) throw err
      startAnalysisProgress()
      return predictCel(modelName, file, handleUploadProgress)
    }
    const follower = followCelJob({
      apiBase: API_BASE,
      jobId: job.job_id,
      onEvent: (event) => setAnalysisProgress((previous) => ({
        ...previous,
        phase: 'processing',
        events: [...(previous.events || []), event],
      })),
      onConnectionChange: (connection) => setAnalysisProgress((previous) => (
        previous.connection === connection ? previous : { ...previous, connection }
      )),
    })
    celJobRef.current = { id: job.job_id, follower, cancelled: false }
    setAnalysisProgress((previous) => ({ ...previous, phase: 'processing', jobId: job.job_id }))
    try {
      await follower.promise
      setAnalysisProgress((previous) => ({ ...previous, fetchingResult: true }))
      return await fetchCelJobResult(job.job_id)
    } catch (err) {
      if (celJobRef.current?.cancelled || err?.kind === 'cancelled') return null
      throw err
    } finally {
      follower.close()
      celJobRef.current = null
    }
  }

  function cancelCelAnalysis() {
    const job = celJobRef.current
    if (!job) return
    job.cancelled = true
    cancelCelJob(job.id)
    job.follower.close()
  }

  async function runCsvPrediction() {
    setError('')
    setJsonResult(null)
    setCsvResult(null)
    setJsonRequest(null)
    resetBatchSelection()
    resetExplanation()

    try {
      requireModel()
      if (!selectedMeta?.ready) {
        throw new Error(selectedMeta?.readiness_reason || 'This model is not ready for predictions.')
      }
      if (!csvFile) {
        throw new Error('Select a CSV or TSV file first.')
      }
      batchSourceRef.current = null
      startAnalysisProgress()
      const result = await predictCsv(selectedModel, csvFile, handleUploadProgress)
      setCsvResult(result)
      return true
    } catch (err) {
      setError(err.response || err.request ? extractApiError(err) : err.message)
      return false
    } finally {
      setLoading(false)
    }
  }

  function handleCelFileChange(file, fileError) {
    setCelFile(file)
    setSampleId('')
    resetBatchSelection()
    resetExplanation()
    setError(fileError || '')
    setJsonResult(null)
    setCsvResult(null)
    setJsonRequest(null)
  }

  function handleCsvFileChange(file, fileError) {
    setCsvFile(file)
    setSampleId('')
    resetBatchSelection()
    resetExplanation()
    setError(fileError || '')
    setJsonResult(null)
    setCsvResult(null)
    setJsonRequest(null)
  }

  function handleJsonInputChange(value) {
    setJsonInput(value)
    resetBatchSelection()
    setJsonResult(null)
    setCsvResult(null)
    setJsonRequest(null)
    resetExplanation()
  }

  function handleSampleIdChange(value) {
    setSampleId(value)
    resetBatchSelection()
    setJsonResult(null)
    setCsvResult(null)
    setJsonRequest(null)
    resetExplanation()
  }

  async function handleExplain() {
    if (!canStartExplanation({
      hasRequest: Boolean(jsonRequest),
      hasPrediction: Boolean(jsonResult),
      modelReady: Boolean(selectedMeta?.ready),
      status: explanationState.status,
      inFlight: Boolean(explanationAbortController.current),
    })) return

    const requestId = explanationRequestId.current + 1
    explanationRequestId.current = requestId
    const abortController = new AbortController()
    explanationAbortController.current = abortController
    dispatchExplanation({ type: 'start', requestId })
    try {
      const result = await explainJson(
        selectedModel,
        jsonRequest.expression,
        jsonRequest.featureIds,
        undefined,
        abortController.signal,
        jsonRequest.sampleId,
      )
      if (!isExplanationForPrediction(result, selectedMeta, jsonResult)) {
        throw new Error('Explanation did not match the current prediction.')
      }
      if (requestId !== explanationRequestId.current) return
      dispatchExplanation({ type: 'success', requestId, result })
    } catch (err) {
      if (requestId !== explanationRequestId.current || abortController.signal.aborted) return
      dispatchExplanation({
        type: 'failure',
        requestId,
        error: err.response || err.request ? extractApiError(err) : err.message,
      })
    } finally {
      if (explanationAbortController.current === abortController) {
        explanationAbortController.current = null
      }
    }
  }

  async function handleBatchExplain(row) {
    const requestKey = `${selectedModel}:${row?.sample_index}`
    setSelectedBatchRow(row)
    if (batchRequestKeyRef.current === requestKey) return

    explanationRequestId.current += 1
    const requestId = explanationRequestId.current
    explanationAbortController.current?.abort()
    const abortController = new AbortController()
    explanationAbortController.current = abortController
    batchRequestKeyRef.current = requestKey
    dispatchExplanation({ type: 'start', requestId })

    try {
      if (!csvFile) {
        throw new Error('Source file unavailable. Upload it again to explain this patient.')
      }
      if (!selectedMeta?.ready || !Array.isArray(selectedMeta.feature_ids)) {
        throw new Error('The model has no verified gene/probe schema.')
      }

      let source = batchSourceRef.current
      if (source?.file !== csvFile || source.modelName !== selectedModel) {
        const text = await csvFile.text()
        if (requestId !== explanationRequestId.current) return
        const parsed = parseBatchExpressionText(text, csvFile.name, selectedMeta.feature_ids)
        if (
          parsed.samples.length !== csvResult?.samples_processed
          || parsed.samples.length !== csvResult?.results?.length
        ) {
          throw new Error('Source file differs from these results. Run the batch prediction again.')
        }
        source = {
          file: csvFile,
          modelName: selectedModel,
          parsed,
          explanations: new Map(),
        }
        batchSourceRef.current = source
      }

      const payload = batchSamplePayload(source.parsed, row)
      if (source.explanations.has(row.sample_index)) {
        dispatchExplanation({
          type: 'success',
          requestId,
          result: source.explanations.get(row.sample_index),
        })
        return
      }

      const result = await explainJson(
        selectedModel,
        payload.expression,
        payload.featureIds,
        undefined,
        abortController.signal,
        payload.sampleId,
      )
      if (
        !isExplanationForPrediction(result, selectedMeta, row)
        || (result.sample_id != null && String(result.sample_id) !== String(payload.sampleId ?? ''))
      ) {
        throw new Error('Explanation did not match this batch patient.')
      }
      if (requestId !== explanationRequestId.current) return
      source.explanations.set(row.sample_index, result)
      dispatchExplanation({ type: 'success', requestId, result })
    } catch (err) {
      if (requestId !== explanationRequestId.current || abortController.signal.aborted) return
      dispatchExplanation({
        type: 'failure',
        requestId,
        error: err.response || err.request ? extractApiError(err) : err.message,
      })
    } finally {
      if (explanationAbortController.current === abortController) {
        explanationAbortController.current = null
        batchRequestKeyRef.current = null
      }
    }
  }

  function handleCloseBatchExplanation() {
    setSelectedBatchRow(null)
  }

  function handleModelChange(name) {
    setSelectedModel(name)
    setSampleId('')
    setCelFile(null)
    setCsvFile(null)
    resetBatchSelection()
    setJsonResult(null)
    setCsvResult(null)
    setJsonRequest(null)
    resetExplanation()
    setError('')
    setPendingMode(null)
    if (name) setWorkflowStep('input')
    else if (workflowStep !== 'start') setWorkflowStep('model')
  }

  function startAnotherAnalysis() {
    setWorkflowStep('input')
    setSampleId('')
    setJsonResult(null)
    setCsvResult(null)
    resetBatchSelection()
    resetExplanation()
  }

  function handleOpenPatientData() {
    setError('')
    shouldScrollToPatientDataRef.current = true
    setWorkflowStep(selectedModel ? 'input' : 'model')
  }

  function handleBackToInput() {
    setPendingMode(null)
    setReviewOpen(false)
    setWorkflowStep('input')
  }

  async function handleRunAnalysis() {
    const mode = pendingMode
    setReviewOpen(false)
    setWorkflowStep('analyzing')
    const success = mode === 'json'
      ? await runJsonPrediction()
      : mode === 'cel'
        ? await runCelPrediction()
        : await runCsvPrediction()
    setPendingMode(null)
    setWorkflowStep(success ? 'results' : 'input')
  }

  function openSingleExplanation() {
    setExplanationTarget(jsonResult)
    setExplanationView(true)
    handleExplain()
  }

  function openBatchExplanation(row) {
    setExplanationTarget(row)
    setExplanationView(true)
    handleBatchExplain(row)
  }

  function closeExplanationView() {
    setExplanationView(false)
    setExplanationTarget(null)
    setSelectedBatchRow(null)
    resetExplanation()
  }

  useEffect(() => {
    if (!shouldScrollToPatientDataRef.current || workflowStep === 'start') return

    patientDataSectionRef.current?.scrollIntoView({
      behavior: 'smooth',
      block: 'start',
    })
    shouldScrollToPatientDataRef.current = false
  }, [workflowStep])

  useEffect(() => {
    // Leaving or closing the page cancels a running CEL job instead of leaving it to run.
    function cancelOnLeave() {
      const job = celJobRef.current
      if (job) cancelCelJob(job.id, { keepalive: true })
    }
    window.addEventListener('pagehide', cancelOnLeave)
    return () => {
      window.removeEventListener('pagehide', cancelOnLeave)
      cancelOnLeave()
    }
  }, [])

  const selectedMeta = models.find((model) => model.name === selectedModel) || null
  const currentTab = acceptsCel(selectedMeta) ? activeTab : 'csv'
  const tabs = [
    ...(acceptsCel(selectedMeta) ? [{ id: 'cel', label: 'One patient', icon: Braces }] : []),
    { id: 'csv', label: acceptsCel(selectedMeta) ? 'Multiple patients' : 'One or more patients', icon: FileSpreadsheet },
  ]

  return (
    <div className="min-h-screen bg-[#f4f7f8]">
      <Header apiStatus={apiStatus} model={selectedMeta} workflowStep={workflowStep} />

      <main className="mx-auto max-w-6xl px-5 py-8 sm:px-8 lg:py-10">
        {workflowStep === 'start' && (
          <div className="space-y-10">
            <section className="max-w-3xl">
              <h2 className="font-display text-4xl font-semibold leading-tight tracking-tight text-slate-950 sm:text-5xl">
                MicroAI
              </h2>
              <p className="mt-5 text-lg leading-8 text-slate-600">
                Explore breast, ovarian and stomach cancer questions using gene expression data.
              </p>
              <p className="mt-3 max-w-2xl text-base leading-7 text-slate-600">
                Choose what you would like to find out, provide patient data, and view the results in a clear and easy-to-understand format.
              </p>
            </section>

            <section className="space-y-6">
              <div>
                <p className="eyebrow">Question selection</p>
                <h3 className="mt-2 text-2xl font-semibold text-slate-950">What would you like to find out?</h3>
              </div>
              <div className="flex justify-start">
                <button
                  type="button"
                  onClick={handleOpenPatientData}
                  className="add-patient-button"
                  aria-label="Add patient data"
                >
                  Add patient data
                </button>
              </div>
              <ModelSelector
                models={models}
                selectedModel={selectedModel}
                onChange={handleModelChange}
                loading={modelsLoading}
                disabled={models.length === 0}
              />
            </section>

            <section className="rounded-2xl border border-slate-200 bg-white p-6 shadow-sm">
              <h3 className="font-display text-2xl font-semibold text-slate-950">How it works</h3>
              <div className="mt-6 grid gap-5 md:grid-cols-2">
                {[
                  ['01 · Choose what you want to find out', 'Select a cancer type, then a question.'],
                  ['02 · Provide patient data', 'Upload the gene expression data for one patient or multiple patients.'],
                  ['03 · Review the result', 'See each patient result in plain language and review the confidence score.'],
                  ['04 · See what influenced it', 'Review the gene activity patterns that were most important in reaching the result.'],
                ].map(([heading, text]) => (
                  <div key={heading} className="rounded-xl border border-slate-200 bg-slate-50 p-4">
                    <p className="text-sm font-semibold text-slate-900">{heading}</p>
                    <p className="mt-2 text-sm leading-6 text-slate-600">{text}</p>
                  </div>
                ))}
              </div>
            </section>

            <section className="rounded-2xl border border-slate-200 bg-slate-50 p-6">
              <h3 className="text-xl font-semibold text-slate-950">Research use only</h3>
              <p className="mt-3 text-sm leading-7 text-slate-600">
                This tool helps make gene expression information easier to explore and understand.
              </p>
              <p className="mt-2 text-sm leading-7 text-slate-600">
                The results are intended to support research and clinical review. They should not be used on their own to diagnose a patient or make treatment decisions.
              </p>
            </section>
          </div>
        )}

        {workflowStep !== 'start' && workflowStep !== 'results' && workflowStep !== 'analyzing' && !explanationView && (
          <div className="space-y-8" ref={patientDataSectionRef} id="patient-data-section">
            <div>
              <p className="eyebrow">02 / Provide patient data</p>
              <h2 className="mt-2 font-display text-3xl font-semibold tracking-tight text-slate-950">Add patient data</h2>
              <p className="mt-2 text-sm text-slate-600">Provide the gene expression data for the patient you want to examine.</p>
            </div>
            <div className="workflow-track" aria-label="Analysis workflow">
              {['Question', 'Patient data', 'Results'].map((label, index) => {
                const step = ['model', 'input', 'results'][index]
                const active = step === workflowStep || (workflowStep === 'input' && step === 'model')
                return <span key={label} className={active ? 'workflow-step workflow-step-active' : 'workflow-step'}><b>0{index + 1}</b>{label}</span>
              })}
            </div>

            {(workflowStep === 'model' || workflowStep === 'input') && (
              <ModelSelector
                models={models}
                selectedModel={selectedModel}
                onChange={handleModelChange}
                loading={modelsLoading}
                disabled={models.length === 0}
              />
            )}

            {workflowStep === 'input' && selectedMeta && (
              <section className="surface-panel p-6">
                <div className="mb-6 border-b border-slate-200 pb-5">
                  <p className="eyebrow">02 / Provide patient data</p>
                  <h3 className="mt-2 text-2xl font-semibold text-slate-950">Add patient data</h3>
                  <p className="mt-2 max-w-2xl text-sm leading-6 text-slate-600">
                    Provide the gene expression data for the patient you want to examine.
                  </p>
                  <div className="mt-4 rounded-xl border border-slate-200 bg-slate-50 p-4">
                    <p className="text-xs font-semibold uppercase tracking-[0.12em] text-slate-500">Question we're exploring</p>
                    <p className="mt-2 text-lg font-semibold text-slate-900">{selectedMeta.predicts_label || 'Selected question'}</p>
                    <p className="mt-2 text-sm leading-6 text-slate-700">{selectedMeta.question}</p>
                  </div>
                  <ModelDetails model={selectedMeta} />
                </div>
                <div className="flex border-b border-slate-200">
                  {tabs.map(({ id, label, icon: Icon }) => (
                    <button key={id} type="button" onClick={() => setActiveTab(id)} className={`-mb-px inline-flex items-center gap-2 border-b-2 px-3 py-3 text-sm font-semibold transition ${currentTab === id ? 'border-[#2f7b78] text-[#1f5f5c]' : 'border-transparent text-slate-500 hover:text-slate-800'}`}>
                      <Icon className="h-4 w-4" />{label}
                    </button>
                  ))}
                </div>
                <div className="pt-6">
                  {currentTab === 'cel'
                    ? <CelTab file={celFile} onFileChange={handleCelFileChange} sampleId={sampleId} onSampleIdChange={handleSampleIdChange} onSubmit={handleCelSubmit} loading={loading} disabled={loading || !selectedMeta?.ready} model={selectedMeta} />
                    : <CsvTab file={csvFile} onFileChange={handleCsvFileChange} isDragging={isDragging} onDragState={setIsDragging} onSubmit={handleCsvSubmit} loading={loading} disabled={loading || !selectedMeta?.ready} model={selectedMeta} />}
                </div>
              </section>
            )}

          </div>
        )}

        <ErrorBanner message={error} />

        {explanationView && (
          <PredictionExplanationPage
            prediction={explanationTarget}
            model={selectedMeta}
            explanation={explanationState.result}
            loading={explanationState.status === 'loading'}
            error={explanationState.error}
            onRetry={explanationTarget?.sample_index != null ? () => handleBatchExplain(explanationTarget) : handleExplain}
            onBack={closeExplanationView}
          />
        )}

        {(workflowStep === 'results' || jsonResult || csvResult) && !loading && !explanationView && (
          <div className="mt-8">
            <div className="mb-5 flex flex-wrap items-end justify-between gap-3">
              <div><p className="eyebrow">05 / Analysis results</p><h2 className="mt-2 font-display text-3xl font-semibold tracking-tight text-slate-950">Model results</h2></div>
              <button type="button" onClick={startAnotherAnalysis} className="text-sm font-semibold text-[#1f5f5c] hover:underline">Start another analysis</button>
            </div>
            <Results jsonResult={jsonResult} csvResult={csvResult} model={selectedMeta} onExplain={handleExplain} onOpenExplanation={openSingleExplanation} onOpenBatchExplanation={openBatchExplanation} explaining={explanationState.status === 'loading'} explanation={explanationState.result} explanationError={explanationState.error} selectedBatchRow={selectedBatchRow} onExplainBatch={handleBatchExplain} onCloseBatchExplanation={handleCloseBatchExplanation} />
          </div>
        )}
      </main>
      {reviewOpen && <AnalysisReviewDialog model={selectedMeta} mode={pendingMode} file={pendingMode === 'cel' ? celFile : csvFile} sampleId={sampleId} onCancel={handleBackToInput} onConfirm={handleRunAnalysis} />}
      {loading && <AnalysisLoadingOverlay mode={pendingMode} progress={analysisProgress} onCancel={pendingMode === 'cel' && analysisProgress.jobId ? cancelCelAnalysis : undefined} />}
    </div>
  )
}
