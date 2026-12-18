// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import type { components } from '@/types/api';

import { DetailsField } from './DetailsField';

type Labels = {
  hyperparameters: string;
  epochs: string;
  learningRate: string;
  batchSize: string;
  loraRank: string;
  loraAlpha: string;
  loraDropout: string;
  datasets: string;
};

type Props = {
  hyperparameters?: components['schemas']['FinetuningHyperparameters'];
  datasets?: { id: string; name: string }[];
  labels: Labels;
};

export const TrainingProvenanceFields = ({
  hyperparameters,
  datasets,
  labels,
}: Props) => (
  <>
    {hyperparameters && (
      <DetailsField label={labels.hyperparameters} className="col-span-2">
        <div className="grid grid-cols-2 gap-2">
          {hyperparameters.epochs !== null && (
            <span>
              {labels.epochs}: {hyperparameters.epochs}
            </span>
          )}
          {hyperparameters.learningRate !== null && (
            <span>
              {labels.learningRate}: {hyperparameters.learningRate}
            </span>
          )}
          {hyperparameters.batchSize !== null && (
            <span>
              {labels.batchSize}: {hyperparameters.batchSize}
            </span>
          )}
          {hyperparameters.lora && hyperparameters.lora.rank !== null && (
            <span>
              {labels.loraRank}: {hyperparameters.lora.rank}
            </span>
          )}
          {hyperparameters.lora && hyperparameters.lora.alpha !== null && (
            <span>
              {labels.loraAlpha}: {hyperparameters.lora.alpha}
            </span>
          )}
          {hyperparameters.lora && hyperparameters.lora.dropout !== null && (
            <span>
              {labels.loraDropout}: {hyperparameters.lora.dropout}
            </span>
          )}
        </div>
      </DetailsField>
    )}
    {datasets && (
      <DetailsField label={labels.datasets} className="col-span-2">
        <ul className="space-y-1">
          {datasets.map((dataset) => (
            <li key={dataset.id}>
              {dataset.name}{' '}
              <span className="font-mono text-xs">({dataset.id})</span>
            </li>
          ))}
        </ul>
      </DetailsField>
    )}
  </>
);
