import assert from 'node:assert/strict'
import { describe, it } from 'node:test'
import { acceptsCel, groupByCancer, interpretClass, interpretPrediction, orderedProbabilities, predictedLabel, summarizeBatch } from './interpret.js'

const relapseModel = {
  predicts: 'relapse',
  predicts_label: 'Disease relapse',
  label_meanings: {
    0: 'No relapse (False)',
    1: 'Relapse (True)',
  },
}

describe('batch result interpretation', () => {
  it('maps TSV-style prediction rows to clinical labels and a class breakdown', () => {
    const tsvResults = [
      { sample_index: 0, prediction: '1', probability: 0.8, class_probabilities: { 0: 0.2, 1: 0.8 } },
      { sample_index: 1, prediction: '0', probability: 0.9, class_probabilities: { 0: 0.9, 1: 0.1 } },
    ]

    assert.equal(interpretClass(tsvResults[0].prediction, relapseModel), 'Relapse')
    assert.equal(interpretClass(tsvResults[1].prediction, relapseModel), 'No relapse')
    assert.deepEqual(summarizeBatch(tsvResults, relapseModel), {
      'No relapse predicted': 1,
      'Relapse predicted': 1,
    })

    const interpreted = interpretPrediction(tsvResults[0].prediction, relapseModel)
    assert.equal(interpreted.target, 'Disease relapse')
    assert.equal(interpreted.classLabel, 'Relapse')
    assert.match(interpreted.summary, /not an independent clinical diagnosis/)
  })
})

const stomachModel = {
  name: 'gse62254_stad_v1',
  cancer_type: 'stomach',
  cancer_label: 'Stomach',
  accepted_inputs: ['csv', 'tsv'],
  classes: ['0', '1', '2', '3'],
  label_meanings: { 0: 'MSI', 1: 'MSS/EMT', 2: 'MSS/TP53+', 3: 'MSS/TP53-' },
}

describe('labels from the API', () => {
  it('counts all four subtypes in model order, including empty ones', () => {
    const counts = summarizeBatch([{ prediction: '3' }, { prediction: '3' }, { prediction: '1' }], stomachModel)
    assert.deepEqual(Object.entries(counts), [
      ['MSI predicted', 0], ['MSS/EMT predicted', 1], ['MSS/TP53+ predicted', 0], ['MSS/TP53- predicted', 2],
    ])
  })

  it('never maps an unknown class to a known label', () => {
    for (const value of ['4', '', null, undefined, 'positive', 'toString']) {
      for (const model of [stomachModel, relapseModel, null]) {
        assert.equal(interpretClass(value, model), 'Unrecognised result')
        assert.equal(predictedLabel(value, model), 'Unrecognised result')
      }
    }
    assert.equal(summarizeBatch([{ prediction: '9' }], stomachModel)['Unrecognised result'], 1)
  })

  it('orders probabilities by model class and keeps unexpected ones', () => {
    const entries = orderedProbabilities({ 9: 0.1, 3: 0.2, 0: 0.7 }, { classes: ['3', '0'] })
    assert.deepEqual(entries.map(([key]) => key), ['3', '0', '9'])
  })

  it('groups models by cancer type and reads accepted inputs', () => {
    const groups = groupByCancer([{ cancer_type: 'breast', cancer_label: 'Breast' }, stomachModel, { cancer_type: 'breast' }])
    assert.deepEqual(groups.map(({ label, models }) => [label, models.length]), [['Breast', 2], ['Stomach', 1]])
    assert.equal(acceptsCel(stomachModel), false)
    assert.equal(acceptsCel({ accepted_inputs: ['cel', 'csv'] }), true)
  })
})
