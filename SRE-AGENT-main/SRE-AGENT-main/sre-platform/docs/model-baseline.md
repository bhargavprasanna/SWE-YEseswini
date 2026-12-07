# Week 1 model decision: logistic regression

## First prediction target

Use logistic regression as the first supervised classification baseline for:

> Given the context available before execution and a proposed action, will that action pass the agreed recovery check?

Label each completed run as `success` or `failure`. Exclude `inconclusive` runs from the first binary training set and report how many were excluded. Keep diagnosis correctness as a separate evaluation measure; an action can recover the service even if the diagnosis was imperfect, and vice versa.

## Candidate input features

Start with small, explainable tabular features from the experience record: scenario ID (encoded categorically), service name, metric names/values relative to normal baseline, diagnosis confidence, and action ID/risk level. Use only information available before the action. Never include the actual outcome or injected-cause ground truth as a feature.

## Why logistic regression first

- It is a simple classification baseline with inspectable coefficients.
- It returns class probabilities that can later be calibrated and evaluated.
- It is a useful comparison point before considering more complex models.

## What not to claim yet

There is no trained model in Week 1 because no labeled incident/action outcome dataset exists yet. Do not report accuracy, success probabilities, or learned action preferences until data has been collected and the evaluation split is defined. Predicting MTTR is a separate regression target and can be considered after enough outcome data exists.

## Later evaluation

When data exists, split by incident run (and preferably hold out scenario variants to test generalization), compare against a simple majority-class or fixed-rule baseline, and report the sample count. Track precision/recall and a probability calibration measure in addition to accuracy; small datasets make all metrics uncertain.
