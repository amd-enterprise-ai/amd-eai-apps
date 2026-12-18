// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

/**
 * Local validation and metadata extraction for a LoRA folder selected through a
 * `webkitdirectory` input, before anything is uploaded.
 *
 * Pure and framework-free: it reads only file names, sizes, and the small
 * metadata files (never the weights), so it can run entirely in the browser
 * ahead of any request. {@link analyzeLoraFolder} is the single entry point; a
 * folder that fails local validation never reaches the network.
 */
import { parse as parseYaml } from 'yaml';

import type { components } from '@/types/api';

const ADAPTER_CONFIG_FILENAME = 'adapter_config.json';

/** PEFT files a LoRA adapter cannot be reconstructed without. Mirrors the API's own set. */
const LORA_REQUIRED_FILES = [
  ADAPTER_CONFIG_FILENAME,
  'adapter_model.safetensors',
] as const;

/** The AIWB-authored recovery mirror written beside an adapter's weights, if one exists. */
export const ADAPTER_MANIFEST_FILENAME = 'adapter-manifest.yaml';

/** Mirrors the API's own `MAX_ARTIFACT_FILES`; exceeding it is rejected on create regardless. */
export const MAX_LORA_FOLDER_FILES = 256;

/**
 * Longest UTF-8 byte length of a single file path relative to the adapter's root. Mirrors the
 * API's own limit, which is what keeps the storage prefix plus the path inside the 1024-byte
 * storage key limit under the longest adapter prefix; a longer path would only fail at multipart
 * start, after other files had already uploaded.
 */
export const MAX_LORA_FILE_PATH_BYTES = 697;

/**
 * Largest single file one multipart upload can carry: the part size the API hands out times its
 * part-count ceiling. A bigger file would fail at its last part, after everything before it had
 * been sent, so it is refused here instead.
 */
export const MAX_LORA_FILE_BYTES = 64 * 1024 * 1024 * 10_000;

/** Mirror the API's own bounds on a manifest's `compatibleWith` and `description`. */
export const MAX_MANIFEST_COMPATIBLE_WITH = 32;
export const MAX_MANIFEST_DESCRIPTION_LENGTH = 2048;

/**
 * Ceiling for the two metadata files that are read into memory as text. Real ones are a few
 * kilobytes; the cap keeps a mis-selected file from being loaded whole before it is parsed.
 */
const MAX_METADATA_FILE_BYTES = 1024 * 1024;

/** Mirrors the API's `CanonicalModelId` pattern, so a bad Adapter ID is caught before create. */
export const LORA_MODEL_ID_PATTERN = /^[a-zA-Z0-9_-]+\/[a-zA-Z0-9._-]+$/;

export type LoraFolderFile = {
  /** Path relative to the selected folder's own root, '/'-separated. */
  relativePath: string;
  file: File;
};

export type LoraFolderIssue =
  | { type: 'missingFiles'; files: string[] }
  | { type: 'tooManyFiles'; count: number; max: number }
  | { type: 'invalidPath'; path: string }
  | { type: 'pathTooLong'; path: string; maxBytes: number }
  | { type: 'fileTooLarge'; path: string; maxBytes: number }
  | { type: 'peftConfigInvalid'; message: string }
  | { type: 'manifestInvalid'; message: string }
  | { type: 'manifestRankMismatch'; manifestRank: number; peftRank: number };

export type LoraHyperparameterPreview = {
  rank: number | null;
  alpha: number | null;
  dropout: number | null;
};

/**
 * The training settings an exported adapter's manifest records. PEFT's `adapter_config.json` has
 * no equivalent, so the manifest is their only source; each is null when the folder states none.
 */
export type LoraTrainingSettings = Pick<
  components['schemas']['FinetuningHyperparameters'],
  'batchSize' | 'epochs' | 'learningRate'
>;

export const NO_TRAINING_SETTINGS: Readonly<LoraTrainingSettings> =
  Object.freeze({
    batchSize: null,
    epochs: null,
    learningRate: null,
  });

export type LoraFolderManifestMetadata = {
  source: 'manifest';
  folderName: string;
  modelId: string;
  displayName: string | null;
  description: string | null;
  compatibleWith: string[];
  rank: number | null;
  /** LoRA rank, alpha and dropout as the PEFT config states them, never the manifest's copy. */
  hyperparameters: LoraHyperparameterPreview;
  trainingSettings: LoraTrainingSettings;
  fileCount: number;
  totalSizeBytes: number;
  files: LoraFolderFile[];
};

export type LoraFolderPeftMetadata = {
  source: 'peft';
  folderName: string;
  /** `base_model_name_or_path` as the PEFT config states it, before catalog matching. */
  baseModelNameOrPath: string | null;
  hyperparameters: LoraHyperparameterPreview;
  fileCount: number;
  totalSizeBytes: number;
  files: LoraFolderFile[];
};

export type LoraFolderMetadata =
  | LoraFolderManifestMetadata
  | LoraFolderPeftMetadata;

export type LoraFolderAnalysis =
  | { valid: false; issues: LoraFolderIssue[] }
  | { valid: true; metadata: LoraFolderMetadata };

/** The name of the selected folder itself, as the browser reports it in `webkitRelativePath`. */
export function getLoraFolderName(fileList: FileList | File[]): string {
  const first = fileList[0];
  const relativePath = first?.webkitRelativePath || first?.name || '';
  return relativePath.split('/')[0];
}

/**
 * Entries the OS or version control add that are not part of the adapter. They are dropped before
 * any validation so they neither count toward the file cap nor get uploaded.
 */
function isJunkEntry(relativePath: string): boolean {
  const segments = relativePath.split('/');
  return segments.includes('.git') || segments.at(-1) === '.DS_Store';
}

/**
 * Strips the selected folder's own name from each file's `webkitRelativePath`, so paths read the
 * same way the API's storage prefix does: relative to the adapter's root, not to whatever the user
 * happened to name the folder on their machine.
 */
export function readLoraFolderFiles(
  fileList: FileList | File[],
): LoraFolderFile[] {
  return Array.from(fileList)
    .map((file) => {
      const relativePath = file.webkitRelativePath || file.name;
      const separatorIndex = relativePath.indexOf('/');
      return {
        relativePath:
          separatorIndex === -1
            ? relativePath
            : relativePath.slice(separatorIndex + 1),
        file,
      };
    })
    .filter((entry) => !isJunkEntry(entry.relativePath));
}

/**
 * AIWB writes its own canonical copy of the manifest at the storage prefix root, so a selected
 * one is read for metadata only and never counted against the file cap or handed on to be sent.
 */
function omitManifest(files: LoraFolderFile[]): LoraFolderFile[] {
  return files.filter(
    (entry) => entry.relativePath !== ADAPTER_MANIFEST_FILENAME,
  );
}

/** The files a selection would actually send: junk and the selected manifest are both excluded. */
export function readUploadableLoraFiles(
  fileList: FileList | File[],
): LoraFolderFile[] {
  return omitManifest(readLoraFolderFiles(fileList));
}

/**
 * Whether a path relative to the adapter's root fails to name one definite file inside it.
 * Mirrors the API's own `path_escapes_prefix` exactly, so a folder this accepts is never refused
 * by the create request it leads to.
 */
export function pathEscapesPrefix(path: string): boolean {
  const segments = path.split('/');
  if (
    segments.some(
      (segment) =>
        segment === '' ||
        segment === '.' ||
        segment === '..' ||
        segment.includes('\\') ||
        segment.includes('\0'),
    )
  ) {
    return true;
  }
  return /^[A-Za-z]:/.test(segments[0]);
}

const toFiniteNumberOrNull = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) ? value : null;

const toStringOrNull = (value: unknown): string | null =>
  typeof value === 'string' ? value : null;

const utf8ByteLength = (value: string): number =>
  new TextEncoder().encode(value).length;

function findPathIssue(path: string): LoraFolderIssue | null {
  if (pathEscapesPrefix(path)) return { type: 'invalidPath', path };
  if (utf8ByteLength(path) > MAX_LORA_FILE_PATH_BYTES) {
    return { type: 'pathTooLong', path, maxBytes: MAX_LORA_FILE_PATH_BYTES };
  }
  return null;
}

function validateFileSet(files: LoraFolderFile[]): LoraFolderIssue[] {
  const issues: LoraFolderIssue[] = [];
  const paths = new Set(files.map((entry) => entry.relativePath));
  const missing = LORA_REQUIRED_FILES.filter((name) => !paths.has(name));
  if (missing.length > 0) {
    issues.push({ type: 'missingFiles', files: missing });
  }

  // The manifest AIWB writes itself does not count against the cap, matching the API's own
  // exemption, so a folder round-tripped through download-then-reupload stays onboardable.
  const ownFileCount = omitManifest(files).length;
  if (ownFileCount > MAX_LORA_FOLDER_FILES) {
    issues.push({
      type: 'tooManyFiles',
      count: ownFileCount,
      max: MAX_LORA_FOLDER_FILES,
    });
  }

  for (const entry of files) {
    const pathIssue = findPathIssue(entry.relativePath);
    if (pathIssue) issues.push(pathIssue);
    if (entry.file.size > MAX_LORA_FILE_BYTES) {
      issues.push({
        type: 'fileTooLarge',
        path: entry.relativePath,
        maxBytes: MAX_LORA_FILE_BYTES,
      });
    }
  }
  return issues;
}

type PeftConfig = {
  rank: number | null;
  alpha: number | null;
  dropout: number | null;
  baseModelNameOrPath: string | null;
};

const isPositiveInteger = (value: number): boolean =>
  Number.isInteger(value) && value >= 1;

// Mirrors the bounds the API enforces on the hyperparameters of a created artifact, so a folder
// the server would refuse is rejected here, before anything is created.
function findPeftRangeProblem(config: PeftConfig): string | null {
  if (config.rank != null && !isPositiveInteger(config.rank)) {
    return `${ADAPTER_CONFIG_FILENAME} r must be a whole number of at least 1`;
  }
  if (config.alpha != null && !isPositiveInteger(config.alpha)) {
    return `${ADAPTER_CONFIG_FILENAME} lora_alpha must be a whole number of at least 1`;
  }
  if (config.dropout != null && !(config.dropout >= 0 && config.dropout < 1)) {
    return `${ADAPTER_CONFIG_FILENAME} lora_dropout must be at least 0 and less than 1`;
  }
  return null;
}

const tooLargeMessage = (filename: string): string =>
  `${filename} is larger than ${MAX_METADATA_FILE_BYTES / 1024 / 1024} MiB`;

async function parsePeftConfig(
  file: File,
): Promise<{ config: PeftConfig } | { issue: LoraFolderIssue }> {
  if (file.size > MAX_METADATA_FILE_BYTES) {
    return {
      issue: {
        type: 'peftConfigInvalid',
        message: tooLargeMessage(ADAPTER_CONFIG_FILENAME),
      },
    };
  }
  let parsed: unknown;
  try {
    parsed = JSON.parse(await file.text());
  } catch (error) {
    return {
      issue: {
        type: 'peftConfigInvalid',
        message: error instanceof Error ? error.message : String(error),
      },
    };
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return {
      issue: {
        type: 'peftConfigInvalid',
        message: `${ADAPTER_CONFIG_FILENAME} must be a JSON object`,
      },
    };
  }
  const record = parsed as Record<string, unknown>;
  const config: PeftConfig = {
    rank: toFiniteNumberOrNull(record.r),
    alpha: toFiniteNumberOrNull(record.lora_alpha),
    dropout: toFiniteNumberOrNull(record.lora_dropout),
    baseModelNameOrPath: toStringOrNull(record.base_model_name_or_path),
  };
  const problem = findPeftRangeProblem(config);
  if (problem) {
    return { issue: { type: 'peftConfigInvalid', message: problem } };
  }
  return { config };
}

type FolderManifest = {
  modelId: string;
  compatibleWith: string[];
  rank: number | null;
  trainingSettings: LoraTrainingSettings;
  displayName: string | null;
  description: string | null;
};

const manifestIssue = (message: string): { issue: LoraFolderIssue } => ({
  issue: { type: 'manifestInvalid', message },
});

/** The first problem with the manifest's model IDs, in the same wording the other issues use. */
function findModelIdProblem(
  modelId: string,
  compatibleWith: unknown[],
): string | null {
  if (!LORA_MODEL_ID_PATTERN.test(modelId)) {
    return `${ADAPTER_MANIFEST_FILENAME} modelId "${modelId}" is not a valid model ID`;
  }
  const invalid = compatibleWith.filter(
    (entry) => typeof entry !== 'string' || !LORA_MODEL_ID_PATTERN.test(entry),
  );
  if (invalid.length > 0) {
    return `${ADAPTER_MANIFEST_FILENAME} compatibleWith has invalid model IDs: ${invalid.map(String).join(', ')}`;
  }
  const duplicates = compatibleWith.filter(
    (entry, index) => compatibleWith.indexOf(entry) !== index,
  );
  if (duplicates.length > 0) {
    return `${ADAPTER_MANIFEST_FILENAME} compatibleWith lists the same model ID more than once: ${Array.from(new Set(duplicates)).join(', ')}`;
  }
  return null;
}

/**
 * Reads the training settings from a manifest's `hyperparameters` block. A missing block or a null
 * field means the exporter had nothing recorded, so it reads as null. The block's `lora` section
 * is deliberately not read: rank, alpha and dropout describe the weights, and
 * `adapter_config.json` beside them is the authority on those.
 *
 * Mirrors the API, which bounds them (batch size and epochs at least 1, learning rate finite and
 * above 0) and, like this, leaves out a block that does not hold up with a warning instead of
 * refusing the adapter: the settings are informational, so a bad block must not block onboarding
 * the adapter's identity. A value left in would make the create request itself fail.
 */
function parseTrainingSettings(value: unknown): LoraTrainingSettings {
  if (value == null) return NO_TRAINING_SETTINGS;
  if (typeof value !== 'object' || Array.isArray(value)) {
    console.warn(
      `${ADAPTER_MANIFEST_FILENAME} hyperparameters must be a YAML mapping; leaving them out`,
    );
    return NO_TRAINING_SETTINGS;
  }
  const block = value as Record<string, unknown>;
  const settings = { ...NO_TRAINING_SETTINGS };
  for (const key of ['batchSize', 'epochs', 'learningRate'] as const) {
    const read = readTrainingSetting(block, key);
    if ('problem' in read) {
      console.warn(`${read.problem}; leaving the hyperparameters out`);
      return NO_TRAINING_SETTINGS;
    }
    settings[key] = read.value;
  }
  return settings;
}

/** The number the manifest records for one setting, null when it is absent, or the problem text. */
function readTrainingSetting(
  block: Record<string, unknown>,
  key: keyof LoraTrainingSettings,
): { value: number | null } | { problem: string } {
  const raw = block[key];
  if (raw == null) return { value: null };
  const wholeNumber = key !== 'learningRate';
  const number = toFiniteNumberOrNull(raw);
  if (number == null || (wholeNumber && !Number.isInteger(number))) {
    return {
      problem: `${ADAPTER_MANIFEST_FILENAME} hyperparameters.${key} must be ${wholeNumber ? 'a whole number' : 'a number'}`,
    };
  }
  if (wholeNumber ? number < 1 : number <= 0) {
    return {
      problem: `${ADAPTER_MANIFEST_FILENAME} hyperparameters.${key} must be ${wholeNumber ? 'at least 1' : 'above 0'}`,
    };
  }
  return { value: number };
}

async function parseManifest(
  file: File,
): Promise<{ manifest: FolderManifest } | { issue: LoraFolderIssue }> {
  if (file.size > MAX_METADATA_FILE_BYTES) {
    return manifestIssue(tooLargeMessage(ADAPTER_MANIFEST_FILENAME));
  }
  let parsed: unknown;
  try {
    parsed = parseYaml(await file.text());
  } catch (error) {
    return manifestIssue(
      error instanceof Error ? error.message : String(error),
    );
  }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) {
    return manifestIssue(`${ADAPTER_MANIFEST_FILENAME} must be a YAML mapping`);
  }
  const record = parsed as Record<string, unknown>;
  if (typeof record.modelId !== 'string' || !record.modelId) {
    return manifestIssue(`${ADAPTER_MANIFEST_FILENAME} is missing modelId`);
  }
  const compatibleWith: unknown[] = Array.isArray(record.compatibleWith)
    ? record.compatibleWith
    : [];
  if (compatibleWith.length === 0) {
    return manifestIssue(
      `${ADAPTER_MANIFEST_FILENAME} must declare at least one compatibleWith entry`,
    );
  }
  if (compatibleWith.length > MAX_MANIFEST_COMPATIBLE_WITH) {
    return manifestIssue(
      `${ADAPTER_MANIFEST_FILENAME} compatibleWith lists ${compatibleWith.length} entries, more than the ${MAX_MANIFEST_COMPATIBLE_WITH} allowed`,
    );
  }
  const problem = findModelIdProblem(record.modelId, compatibleWith);
  if (problem) return manifestIssue(problem);
  const description = toStringOrNull(record.description);
  // Counted in code points, as the API counts characters, not in UTF-16 units.
  if (
    description != null &&
    Array.from(description).length > MAX_MANIFEST_DESCRIPTION_LENGTH
  ) {
    return manifestIssue(
      `${ADAPTER_MANIFEST_FILENAME} description is longer than ${MAX_MANIFEST_DESCRIPTION_LENGTH} characters`,
    );
  }
  const rank = toFiniteNumberOrNull(record.rank);
  if (rank != null && !isPositiveInteger(rank)) {
    return manifestIssue(
      `${ADAPTER_MANIFEST_FILENAME} rank must be a whole number of at least 1`,
    );
  }
  return {
    manifest: {
      modelId: record.modelId,
      compatibleWith: compatibleWith as string[],
      rank,
      trainingSettings: parseTrainingSettings(record.hyperparameters),
      displayName: toStringOrNull(record.displayName),
      description,
    },
  };
}

/**
 * Validates a selected LoRA folder and extracts the metadata the onboarding modal previews.
 * Never uploads anything and never reads a file larger than the small metadata files
 * (`adapter_config.json`, `adapter-manifest.yaml`); the weights are only sized, never read.
 */
export async function analyzeLoraFolder(
  fileList: FileList | File[],
): Promise<LoraFolderAnalysis> {
  const files = readLoraFolderFiles(fileList);
  const folderName = getLoraFolderName(fileList);
  const issues = validateFileSet(files);
  if (issues.length > 0) {
    return { valid: false, issues };
  }

  const configEntry = files.find(
    (entry) => entry.relativePath === ADAPTER_CONFIG_FILENAME,
  );
  // validateFileSet already guarantees this file is present.
  const peftResult = await parsePeftConfig(configEntry!.file);
  if ('issue' in peftResult) {
    return { valid: false, issues: [peftResult.issue] };
  }
  const { config } = peftResult;
  const hyperparameters: LoraHyperparameterPreview = {
    rank: config.rank,
    alpha: config.alpha,
    dropout: config.dropout,
  };

  const manifestEntry = files.find(
    (entry) => entry.relativePath === ADAPTER_MANIFEST_FILENAME,
  );
  if (!manifestEntry) {
    return {
      valid: true,
      metadata: {
        source: 'peft',
        folderName,
        baseModelNameOrPath: config.baseModelNameOrPath,
        hyperparameters,
        fileCount: files.length,
        totalSizeBytes: files.reduce((sum, entry) => sum + entry.file.size, 0),
        files,
      },
    };
  }

  const manifestResult = await parseManifest(manifestEntry.file);
  if ('issue' in manifestResult) {
    return { valid: false, issues: [manifestResult.issue] };
  }
  const { manifest } = manifestResult;
  if (
    manifest.rank != null &&
    config.rank != null &&
    manifest.rank !== config.rank
  ) {
    return {
      valid: false,
      issues: [
        {
          type: 'manifestRankMismatch',
          manifestRank: manifest.rank,
          peftRank: config.rank,
        },
      ],
    };
  }

  const ownFiles = omitManifest(files);
  return {
    valid: true,
    metadata: {
      source: 'manifest',
      folderName,
      modelId: manifest.modelId,
      displayName: manifest.displayName,
      description: manifest.description,
      compatibleWith: manifest.compatibleWith,
      rank: manifest.rank ?? config.rank,
      hyperparameters,
      trainingSettings: manifest.trainingSettings,
      fileCount: ownFiles.length,
      totalSizeBytes: ownFiles.reduce((sum, entry) => sum + entry.file.size, 0),
      files: ownFiles,
    },
  };
}
