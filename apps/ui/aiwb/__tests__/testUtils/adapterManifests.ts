// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

// Verbatim output of the API's `serialize_adapter_manifest` for an adapter trained with recorded
// hyperparameters: camelCase keys, and the `lora` section alongside the three training settings.
// Shared so the parser and the onboarding modal are both exercised on the shape the exporter
// really writes.
export const EXPORTED_MANIFEST = [
  'modelId: example-org/my-adapter',
  'compatibleWith:',
  '- example-org/example-model',
  'rank: 16',
  'displayName: My Adapter',
  'trainingDatasets:',
  '- id: example-dataset-id',
  '  name: Example training dataset',
  'hyperparameters:',
  '  batchSize: 2',
  '  epochs: 3',
  '  learningRate: 1.5',
  '  lora:',
  '    rank: 16',
  '    alpha: 32',
  '    dropout: 0.1',
  '',
].join('\n');
