// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

const mockParseAllDocuments = vi.hoisted(() => vi.fn());

vi.mock('yaml', () => ({
  parseAllDocuments: (...args: unknown[]) => mockParseAllDocuments(...args),
}));

import { createManifestYamlValidators } from '@/components/features/secrets/secretManifestYaml';

describe('secretManifestYaml malformed parser branch', () => {
  const { validateExternalSecretYaml } = createManifestYamlValidators();

  beforeEach(() => {
    mockParseAllDocuments.mockReset();
  });

  it('returns malformed error when yaml parser throws', () => {
    mockParseAllDocuments.mockImplementation(() => {
      throw new Error('parser failure');
    });

    expect(validateExternalSecretYaml('apiVersion: v1')).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.malformed',
    });
  });

  it('covers yamlDoc missing toJSON fallback branch', () => {
    mockParseAllDocuments.mockReturnValue([{}]);

    expect(validateExternalSecretYaml('apiVersion: v1')).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.incorrectGroup',
    });
  });
});
