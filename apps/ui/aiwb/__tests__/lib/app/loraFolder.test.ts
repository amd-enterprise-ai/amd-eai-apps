// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { afterEach, describe, expect, it, vi } from 'vitest';

import { EXPORTED_MANIFEST } from '@/__tests__/testUtils/adapterManifests';
import {
  ADAPTER_MANIFEST_FILENAME,
  analyzeLoraFolder,
  MAX_LORA_FILE_BYTES,
  MAX_LORA_FILE_PATH_BYTES,
  MAX_LORA_FOLDER_FILES,
  MAX_MANIFEST_COMPATIBLE_WITH,
  MAX_MANIFEST_DESCRIPTION_LENGTH,
  NO_TRAINING_SETTINGS,
  pathEscapesPrefix,
} from '@/lib/app/loraFolder';

// jsdom's File has no text()/arrayBuffer(), unlike a real browser's; the parser under test reads
// file contents through text(), so the tests need it even though production code does not.
if (typeof File.prototype.text !== 'function') {
  File.prototype.text = function (this: Blob) {
    return new Promise<string>((resolve, reject) => {
      const reader = new FileReader();
      reader.onerror = () => reject(reader.error);
      reader.onload = () => resolve(String(reader.result));
      reader.readAsText(this);
    });
  };
}

function folderFile(relativePath: string, content: string): File {
  const name = relativePath.split('/').pop() ?? relativePath;
  const file = new File([content], name);
  Object.defineProperty(file, 'webkitRelativePath', {
    value: `my-lora/${relativePath}`,
    configurable: true,
  });
  return file;
}

const VALID_PEFT_CONFIG = JSON.stringify({
  r: 16,
  lora_alpha: 32,
  lora_dropout: 0.1,
  base_model_name_or_path: 'example-org/example-model',
});

const weightsFile = () => folderFile('adapter_model.safetensors', 'weights');

describe('analyzeLoraFolder', () => {
  it('returns peft metadata for a complete folder without a manifest', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
    ]);

    expect(result.valid).toBe(true);
    if (!result.valid) return;
    expect(result.metadata).toMatchObject({
      source: 'peft',
      baseModelNameOrPath: 'example-org/example-model',
      hyperparameters: { rank: 16, alpha: 32, dropout: 0.1 },
      fileCount: 2,
    });
  });

  it('returns manifest metadata when a valid manifest is present, and excludes it from the file count', async () => {
    const manifest = [
      'modelId: example-org/my-adapter',
      'compatibleWith:',
      '  - example-org/example-model',
      'rank: 16',
      'displayName: My Adapter',
      'description: A test adapter',
    ].join('\n');

    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ]);

    expect(result.valid).toBe(true);
    if (!result.valid) return;
    expect(result.metadata).toMatchObject({
      source: 'manifest',
      modelId: 'example-org/my-adapter',
      displayName: 'My Adapter',
      description: 'A test adapter',
      compatibleWith: ['example-org/example-model'],
      rank: 16,
      fileCount: 2,
    });
    // AIWB writes its own canonical copy of the manifest at the storage prefix root, so the
    // selected one must never be handed on as a file to upload.
    expect(result.metadata.files.map((entry) => entry.relativePath)).toEqual([
      'adapter_config.json',
      'adapter_model.safetensors',
    ]);
  });

  it('is invalid when a required PEFT file is missing, and fires no request', async () => {
    const result = await analyzeLoraFolder([weightsFile()]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues).toEqual([
      { type: 'missingFiles', files: ['adapter_config.json'] },
    ]);
  });

  it('is invalid when the folder has more files than the cap', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      ...Array.from({ length: MAX_LORA_FOLDER_FILES }, (_, index) =>
        folderFile(`extra-${index}.bin`, 'x'),
      ),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues).toContainEqual({
      type: 'tooManyFiles',
      count: MAX_LORA_FOLDER_FILES + 2,
      max: MAX_LORA_FOLDER_FILES,
    });
  });

  describe('file cap with a manifest', () => {
    const manifest = [
      'modelId: example-org/my-adapter',
      'compatibleWith:',
      '  - example-org/example-model',
      'rank: 16',
    ].join('\n');

    // The two required files plus filler, so the folder holds exactly `ownFiles` files of its own.
    const folderWithOwnFiles = (ownFiles: number): File[] => [
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      ...Array.from({ length: ownFiles - 2 }, (_, index) =>
        folderFile(`extra-${index}.bin`, 'x'),
      ),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ];

    it('does not count the manifest against the cap, so a re-uploaded download stays valid', async () => {
      const result = await analyzeLoraFolder(
        folderWithOwnFiles(MAX_LORA_FOLDER_FILES),
      );

      expect(result.valid).toBe(true);
    });

    it('still rejects a folder one file over the cap, counting only its own files', async () => {
      const result = await analyzeLoraFolder(
        folderWithOwnFiles(MAX_LORA_FOLDER_FILES + 1),
      );

      expect(result.valid).toBe(false);
      if (result.valid) return;
      expect(result.issues).toContainEqual({
        type: 'tooManyFiles',
        count: MAX_LORA_FOLDER_FILES + 1,
        max: MAX_LORA_FOLDER_FILES,
      });
    });
  });

  it('is invalid when a file path escapes the folder root', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile('../escape.bin', 'x'),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues).toContainEqual({
      type: 'invalidPath',
      path: '../escape.bin',
    });
  });

  describe('file path byte budget', () => {
    const byteLength = (value: string): number =>
      new TextEncoder().encode(value).length;
    const analyzeWithPath = (path: string) =>
      analyzeLoraFolder([
        folderFile('adapter_config.json', VALID_PEFT_CONFIG),
        weightsFile(),
        folderFile(path, 'x'),
      ]);

    it.each([
      ['ASCII', 'a'],
      ['two-byte', 'é'],
      ['three-byte', '日'],
      ['four-byte', '😀'],
    ])('accepts a %s path exactly at the byte limit', async (_label, char) => {
      const unit = byteLength(char);
      const path =
        char.repeat(Math.floor(MAX_LORA_FILE_PATH_BYTES / unit)) +
        'a'.repeat(MAX_LORA_FILE_PATH_BYTES % unit);

      const result = await analyzeWithPath(path);

      expect(byteLength(path)).toBe(MAX_LORA_FILE_PATH_BYTES);
      expect(result.valid).toBe(true);
    });

    it.each([
      ['ASCII', 'a'],
      ['two-byte', 'é'],
      ['three-byte', '日'],
      ['four-byte', '😀'],
    ])('rejects a %s path one byte over the limit', async (_label, char) => {
      const unit = byteLength(char);
      const path =
        char.repeat(Math.floor(MAX_LORA_FILE_PATH_BYTES / unit)) +
        'a'.repeat((MAX_LORA_FILE_PATH_BYTES % unit) + 1);

      const result = await analyzeWithPath(path);

      expect(byteLength(path)).toBe(MAX_LORA_FILE_PATH_BYTES + 1);
      expect(result.valid).toBe(false);
      if (result.valid) return;
      expect(result.issues).toContainEqual({
        type: 'pathTooLong',
        path,
        maxBytes: MAX_LORA_FILE_PATH_BYTES,
      });
    });

    it('counts bytes rather than characters for a path that is short in characters', async () => {
      const path = '日'.repeat(233);

      const result = await analyzeWithPath(path);

      expect(path.length).toBeLessThan(MAX_LORA_FILE_PATH_BYTES);
      expect(result.valid).toBe(false);
    });

    it('measures the whole nested path, not only the file name', async () => {
      const path = `${'日'.repeat(100)}/${'日'.repeat(100)}/${'日'.repeat(40)}.bin`;

      const result = await analyzeWithPath(path);

      expect(byteLength(path)).toBeGreaterThan(MAX_LORA_FILE_PATH_BYTES);
      expect(result.valid).toBe(false);
    });

    it('reports an invalid path once rather than also as too long', async () => {
      const path = `../${'a'.repeat(MAX_LORA_FILE_PATH_BYTES)}`;

      const result = await analyzeWithPath(path);

      expect(result.valid).toBe(false);
      if (result.valid) return;
      expect(result.issues).toEqual([{ type: 'invalidPath', path }]);
    });
  });

  it('is invalid when adapter_config.json is not valid JSON', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', '{not json'),
      weightsFile(),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0].type).toBe('peftConfigInvalid');
  });

  it.each([
    ['rank is zero', { r: 0, lora_alpha: 32, lora_dropout: 0.1 }, 'r'],
    ['rank is fractional', { r: 16.5, lora_alpha: 32, lora_dropout: 0.1 }, 'r'],
    [
      'alpha is zero',
      { r: 16, lora_alpha: 0, lora_dropout: 0.1 },
      'lora_alpha',
    ],
    [
      'dropout is 1',
      { r: 16, lora_alpha: 32, lora_dropout: 1 },
      'lora_dropout',
    ],
    [
      'dropout is negative',
      { r: 16, lora_alpha: 32, lora_dropout: -0.1 },
      'lora_dropout',
    ],
  ])(
    'is invalid when %s, matching what the API refuses',
    async (_label, config, field) => {
      const result = await analyzeLoraFolder([
        folderFile('adapter_config.json', JSON.stringify(config)),
        weightsFile(),
      ]);

      expect(result.valid).toBe(false);
      if (result.valid) return;
      expect(result.issues).toHaveLength(1);
      expect(result.issues[0]).toMatchObject({ type: 'peftConfigInvalid' });
      expect(JSON.stringify(result.issues[0])).toContain(field);
    },
  );

  it('accepts dropout of zero', async () => {
    const result = await analyzeLoraFolder([
      folderFile(
        'adapter_config.json',
        JSON.stringify({ r: 16, lora_alpha: 32, lora_dropout: 0 }),
      ),
      weightsFile(),
    ]);

    expect(result.valid).toBe(true);
  });

  it('is invalid when the manifest rank is not a positive whole number', async () => {
    const manifest = [
      'modelId: example-org/my-adapter',
      'compatibleWith:',
      '  - example-org/example-model',
      'rank: 0',
    ].join('\n');

    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({ type: 'manifestInvalid' });
  });

  it('is invalid when the manifest is not valid YAML', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, ':::not yaml:::'),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0].type).toBe('manifestInvalid');
  });

  it('is invalid when the manifest is missing modelId', async () => {
    const manifest = 'compatibleWith:\n  - example-org/example-model\n';

    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({ type: 'manifestInvalid' });
  });

  it('is invalid when the manifest declares no compatibleWith entries', async () => {
    const manifest = 'modelId: example-org/my-adapter\n';

    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({ type: 'manifestInvalid' });
  });

  it('is invalid when the manifest rank disagrees with the PEFT config rank', async () => {
    const manifest = [
      'modelId: example-org/my-adapter',
      'compatibleWith:',
      '  - example-org/example-model',
      'rank: 32',
    ].join('\n');

    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues).toEqual([
      { type: 'manifestRankMismatch', manifestRank: 32, peftRank: 16 },
    ]);
  });

  it('reports missing or non-numeric hyperparameters as null rather than guessing', async () => {
    const config = JSON.stringify({ r: 'not-a-number' });

    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', config),
      weightsFile(),
    ]);

    expect(result.valid).toBe(true);
    if (!result.valid) return;
    expect(result.metadata.hyperparameters).toEqual({
      rank: null,
      alpha: null,
      dropout: null,
    });
  });
});

const MANIFEST_HEAD = [
  'modelId: example-org/my-adapter',
  'compatibleWith:',
  '  - example-org/example-model',
];

const analyzeWithManifest = (manifest: string) =>
  analyzeLoraFolder([
    folderFile('adapter_config.json', VALID_PEFT_CONFIG),
    weightsFile(),
    folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
  ]);

describe('analyzeLoraFolder manifest training settings', () => {
  it('reads the training settings an exported manifest records', async () => {
    const result = await analyzeWithManifest(EXPORTED_MANIFEST);

    expect(result.valid).toBe(true);
    if (!result.valid || result.metadata.source !== 'manifest') return;
    expect(result.metadata.trainingSettings).toEqual({
      batchSize: 2,
      epochs: 3,
      learningRate: 1.5,
    });
  });

  // The manifest's `lora` section sits inside the block the settings are read from, so this keeps
  // that parser from ever feeding it into what the weights are described by.
  it('keeps describing the weights by the PEFT config when the manifest states other LoRA values', async () => {
    const manifest = EXPORTED_MANIFEST.replace(
      'alpha: 32',
      'alpha: 99',
    ).replace('dropout: 0.1', 'dropout: 0.5');

    const result = await analyzeWithManifest(manifest);

    expect(result.valid).toBe(true);
    if (!result.valid) return;
    expect(result.metadata.hyperparameters).toEqual({
      rank: 16,
      alpha: 32,
      dropout: 0.1,
    });
  });

  it('keeps nulls the exporter wrote as unset settings', async () => {
    const manifest = [
      ...MANIFEST_HEAD,
      'hyperparameters:',
      '  batchSize: null',
      '  epochs: 3',
      '  learningRate: null',
      '  lora: null',
    ].join('\n');

    const result = await analyzeWithManifest(manifest);

    expect(result.valid).toBe(true);
    if (!result.valid || result.metadata.source !== 'manifest') return;
    expect(result.metadata.trainingSettings).toEqual({
      batchSize: null,
      epochs: 3,
      learningRate: null,
    });
  });

  it.each([
    ['no hyperparameters block', []],
    ['an empty hyperparameters block', ['hyperparameters:']],
    ['a block without the settings', ['hyperparameters:', '  lora: null']],
  ])('reads every setting as unset for %s', async (_label, lines) => {
    const result = await analyzeWithManifest(
      [...MANIFEST_HEAD, ...lines].join('\n'),
    );

    expect(result.valid).toBe(true);
    if (!result.valid || result.metadata.source !== 'manifest') return;
    expect(result.metadata.trainingSettings).toEqual({
      batchSize: null,
      epochs: null,
      learningRate: null,
    });
  });

  describe('with a malformed hyperparameters block', () => {
    afterEach(() => {
      vi.restoreAllMocks();
    });

    it.each([
      ['a non-numeric batch size', 'batchSize: many', 'batchSize'],
      ['a fractional batch size', 'batchSize: 2.5', 'batchSize'],
      ['a fractional epoch count', 'epochs: 1.5', 'epochs'],
      ['a non-numeric epoch count', 'epochs: "3"', 'epochs'],
      ['a non-numeric learning rate', 'learningRate: fast', 'learningRate'],
      ['a non-finite learning rate', 'learningRate: .inf', 'learningRate'],
      [
        'a learning rate that is not a number',
        'learningRate: .nan',
        'learningRate',
      ],
      ['a batch size of zero', 'batchSize: 0', 'batchSize'],
      ['a negative batch size', 'batchSize: -4', 'batchSize'],
      ['a negative epoch count', 'epochs: -1', 'epochs'],
      ['an epoch count of zero', 'epochs: 0', 'epochs'],
      ['a learning rate of zero', 'learningRate: 0', 'learningRate'],
      ['a negative learning rate', 'learningRate: -0.5', 'learningRate'],
    ])(
      'still onboards the adapter with %s, warning about the field',
      async (_label, line, field) => {
        const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
        const manifest = [...MANIFEST_HEAD, 'hyperparameters:', `  ${line}`];

        const result = await analyzeWithManifest(manifest.join('\n'));

        expect(result.valid).toBe(true);
        if (!result.valid || result.metadata.source !== 'manifest') return;
        expect(result.metadata.modelId).toBe('example-org/my-adapter');
        expect(result.metadata.rank).toBe(16);
        expect(result.metadata.trainingSettings).toEqual(NO_TRAINING_SETTINGS);
        expect(warn).toHaveBeenCalledWith(
          expect.stringContaining(`hyperparameters.${field}`),
        );
      },
    );

    it('leaves out every setting when only some of them are malformed', async () => {
      vi.spyOn(console, 'warn').mockImplementation(() => {});
      const manifest = [
        ...MANIFEST_HEAD,
        'hyperparameters:',
        '  batchSize: 2',
        '  epochs: many',
        '  learningRate: 1.5',
      ];

      const result = await analyzeWithManifest(manifest.join('\n'));

      expect(result.valid).toBe(true);
      if (!result.valid || result.metadata.source !== 'manifest') return;
      expect(result.metadata.trainingSettings).toEqual(NO_TRAINING_SETTINGS);
    });

    it.each([
      ['a list', ['hyperparameters:', '  - 3']],
      ['a scalar', ['hyperparameters: 3']],
    ])(
      'still onboards the adapter when the block is %s',
      async (_label, lines) => {
        const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});

        const result = await analyzeWithManifest(
          [...MANIFEST_HEAD, ...lines].join('\n'),
        );

        expect(result.valid).toBe(true);
        if (!result.valid || result.metadata.source !== 'manifest') return;
        expect(result.metadata.modelId).toBe('example-org/my-adapter');
        expect(result.metadata.trainingSettings).toEqual(NO_TRAINING_SETTINGS);
        expect(warn).toHaveBeenCalledWith(
          expect.stringContaining('hyperparameters must be a YAML mapping'),
        );
      },
    );
  });
});

describe('analyzeLoraFolder junk entries', () => {
  it('skips OS and version-control entries, so they are neither counted nor uploaded', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile('.DS_Store', 'junk'),
      folderFile('nested/.DS_Store', 'junk'),
      folderFile('.git/config', 'junk'),
      folderFile('.git/objects/ab/cdef', 'junk'),
    ]);

    expect(result.valid).toBe(true);
    if (!result.valid) return;
    expect(result.metadata.fileCount).toBe(2);
    expect(result.metadata.files.map((entry) => entry.relativePath)).toEqual([
      'adapter_config.json',
      'adapter_model.safetensors',
    ]);
  });

  it('does not count junk entries toward the file cap', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      ...Array.from({ length: MAX_LORA_FOLDER_FILES }, (_, index) =>
        folderFile(`.git/objects/${index}`, 'x'),
      ),
    ]);

    expect(result.valid).toBe(true);
  });

  it('keeps a file that merely looks similar to a junk entry', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile('.gitignore', 'x'),
      folderFile('notes.DS_Store', 'x'),
    ]);

    expect(result.valid).toBe(true);
    if (!result.valid) return;
    expect(result.metadata.fileCount).toBe(4);
  });
});

describe('analyzeLoraFolder metadata files', () => {
  // A file reporting a large size without allocating it, plus a spy that proves it was never read.
  function oversizedFile(relativePath: string): {
    file: File;
    readText: ReturnType<typeof vi.spyOn>;
  } {
    const file = folderFile(relativePath, '{}');
    Object.defineProperty(file, 'size', { value: 100 * 1024 * 1024 });
    return { file, readText: vi.spyOn(file, 'text') };
  }

  it('rejects an oversized adapter_config.json without reading it', async () => {
    const { file, readText } = oversizedFile('adapter_config.json');

    const result = await analyzeLoraFolder([file, weightsFile()]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({ type: 'peftConfigInvalid' });
    expect(readText).not.toHaveBeenCalled();
  });

  it('rejects an oversized manifest without reading it', async () => {
    const { file, readText } = oversizedFile(ADAPTER_MANIFEST_FILENAME);

    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      file,
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({ type: 'manifestInvalid' });
    expect(readText).not.toHaveBeenCalled();
  });

  it('rejects a JSON array as adapter_config.json', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', '[{"r": 16}]'),
      weightsFile(),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues).toEqual([
      {
        type: 'peftConfigInvalid',
        message: 'adapter_config.json must be a JSON object',
      },
    ]);
  });

  it('rejects a YAML list as the manifest', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, '- modelId: example-org/a\n'),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({ type: 'manifestInvalid' });
  });
});

describe('analyzeLoraFolder manifest model IDs', () => {
  async function analyzeWithManifest(manifest: string) {
    return analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      weightsFile(),
      folderFile(ADAPTER_MANIFEST_FILENAME, manifest),
    ]);
  }

  it('rejects a modelId that is not a valid model ID', async () => {
    const result = await analyzeWithManifest(
      'modelId: not a model id\ncompatibleWith:\n  - example-org/example-model\n',
    );

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({
      type: 'manifestInvalid',
      message: expect.stringContaining('modelId'),
    });
  });

  it('rejects compatibleWith entries that are not valid model IDs', async () => {
    const result = await analyzeWithManifest(
      [
        'modelId: example-org/my-adapter',
        'compatibleWith:',
        '  - example-org/example-model',
        '  - missing-slash',
        '  - 42',
      ].join('\n'),
    );

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({
      type: 'manifestInvalid',
      message: expect.stringContaining('missing-slash, 42'),
    });
  });

  it('rejects a compatibleWith list that repeats a model ID', async () => {
    const result = await analyzeWithManifest(
      [
        'modelId: example-org/my-adapter',
        'compatibleWith:',
        '  - example-org/example-model',
        '  - example-org/example-model',
      ].join('\n'),
    );

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({
      type: 'manifestInvalid',
      message: expect.stringContaining('more than once'),
    });
  });

  it('rejects a manifest listing more compatible models than the API accepts', async () => {
    const entries = Array.from(
      { length: MAX_MANIFEST_COMPATIBLE_WITH + 1 },
      (_, index) => `  - example-org/model-${index}`,
    );
    const result = await analyzeWithManifest(
      ['modelId: example-org/my-adapter', 'compatibleWith:', ...entries].join(
        '\n',
      ),
    );

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({
      type: 'manifestInvalid',
      message: expect.stringContaining('compatibleWith'),
    });
  });

  it('accepts a manifest at the compatible-model limit', async () => {
    const entries = Array.from(
      { length: MAX_MANIFEST_COMPATIBLE_WITH },
      (_, index) => `  - example-org/model-${index}`,
    );
    const result = await analyzeWithManifest(
      ['modelId: example-org/my-adapter', 'compatibleWith:', ...entries].join(
        '\n',
      ),
    );

    expect(result.valid).toBe(true);
  });

  it('rejects a manifest description longer than the API accepts', async () => {
    const result = await analyzeWithManifest(
      [
        'modelId: example-org/my-adapter',
        'compatibleWith:',
        '  - example-org/example-model',
        `description: ${'a'.repeat(MAX_MANIFEST_DESCRIPTION_LENGTH + 1)}`,
      ].join('\n'),
    );

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues[0]).toMatchObject({
      type: 'manifestInvalid',
      message: expect.stringContaining('description'),
    });
  });

  it('counts a description in characters, as the API does, not in UTF-16 units', async () => {
    // Each emoji is one character but two UTF-16 units, so this is within the limit by characters
    // and over it by `.length`.
    const result = await analyzeWithManifest(
      [
        'modelId: example-org/my-adapter',
        'compatibleWith:',
        '  - example-org/example-model',
        `description: "${'😀'.repeat(MAX_MANIFEST_DESCRIPTION_LENGTH)}"`,
      ].join('\n'),
    );

    expect(result.valid).toBe(true);
  });
});

describe('analyzeLoraFolder file size', () => {
  function hugeFile(relativePath: string, sizeBytes: number): File {
    const file = folderFile(relativePath, 'x');
    Object.defineProperty(file, 'size', { value: sizeBytes });
    return file;
  }

  it('rejects a file too large for one multipart upload, before anything is sent', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      hugeFile('adapter_model.safetensors', MAX_LORA_FILE_BYTES + 1),
    ]);

    expect(result.valid).toBe(false);
    if (result.valid) return;
    expect(result.issues).toEqual([
      {
        type: 'fileTooLarge',
        path: 'adapter_model.safetensors',
        maxBytes: MAX_LORA_FILE_BYTES,
      },
    ]);
  });

  it('accepts a file exactly at the limit', async () => {
    const result = await analyzeLoraFolder([
      folderFile('adapter_config.json', VALID_PEFT_CONFIG),
      hugeFile('adapter_model.safetensors', MAX_LORA_FILE_BYTES),
    ]);

    expect(result.valid).toBe(true);
  });
});

describe('pathEscapesPrefix', () => {
  it.each([
    ['', true],
    ['.', true],
    ['..', true],
    ['a/../b', true],
    ['a\\b', true],
    ['a\0b', true],
    ['C:evil', true],
    ['weights/part-1.bin', false],
    ['adapter_config.json', false],
  ])('treats %j as escaping = %p', (path, expected) => {
    expect(pathEscapesPrefix(path)).toBe(expected);
  });
});
