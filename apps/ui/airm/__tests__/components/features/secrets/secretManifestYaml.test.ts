// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT
import { createManifestYamlValidators } from '@/components/features/secrets/secretManifestYaml';

describe('secretManifestYaml validators', () => {
  const { validateExternalSecretYaml, validateKubernetesSecretYaml } =
    createManifestYamlValidators();

  it('returns multiple-documents style validation error for non-string input', () => {
    expect(validateExternalSecretYaml(null as unknown as string)).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.multiple',
    });
  });

  it('returns multiple-documents error', () => {
    const yaml = `
apiVersion: external-secrets.io/v1beta1
kind: ExternalSecret
metadata:
  name: ext-secret-1
---
apiVersion: external-secrets.io/v1beta1
kind: ExternalSecret
metadata:
  name: ext-secret-2
`;
    expect(validateExternalSecretYaml(yaml)).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.multiple',
    });
  });

  it('returns incorrect group when external secret api group is invalid', () => {
    const yaml = `
apiVersion: wrong-group/v1beta1
kind: ExternalSecret
metadata:
  name: ext-secret
`;
    expect(validateExternalSecretYaml(yaml)).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.incorrectGroup',
    });
  });

  it('returns incorrect version for kubernetes secret validator', () => {
    const yaml = `
apiVersion: v2
kind: Secret
metadata:
  name: kube-secret
`;
    expect(validateKubernetesSecretYaml(yaml)).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.incorrectVersion',
    });
  });

  it('returns incorrect kind error', () => {
    const yaml = `
apiVersion: v1
kind: ConfigMap
metadata:
  name: kube-secret
`;
    expect(validateKubernetesSecretYaml(yaml)).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.incorrectKind',
    });
  });

  it('returns no-name error when metadata.name is missing/empty/non-string', () => {
    const missingNameYaml = `
apiVersion: v1
kind: Secret
metadata: {}
`;
    expect(validateKubernetesSecretYaml(missingNameYaml)).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.noName',
    });

    const emptyNameYaml = `
apiVersion: v1
kind: Secret
metadata:
  name: ""
`;
    expect(validateKubernetesSecretYaml(emptyNameYaml)).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.noName',
    });

    const nonStringNameYaml = `
apiVersion: v1
kind: Secret
metadata:
  name: 123
`;
    expect(validateKubernetesSecretYaml(nonStringNameYaml)).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.noName',
    });
  });

  it('returns invalid-name error when metadata.name fails regex', () => {
    const yaml = `
apiVersion: external-secrets.io/v1beta1
kind: ExternalSecret
metadata:
  name: Bad_Name
`;
    expect(validateExternalSecretYaml(yaml)).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.invalidName',
    });
  });

  it('returns incorrect group for empty external apiVersion', () => {
    const yaml = `
kind: ExternalSecret
metadata:
  name: ext-secret
`;
    expect(validateExternalSecretYaml(yaml)).toEqual({
      ok: false,
      error: 'form.add.field.manifest.error.yaml.incorrectGroup',
    });
  });

  it('returns success for valid external and kubernetes secret manifests', () => {
    const externalYaml = `
apiVersion: external-secrets.io/v1beta1
kind: ExternalSecret
metadata:
  name: ext-secret
`;
    const externalResult = validateExternalSecretYaml(externalYaml);
    expect(externalResult.ok).toBe(true);
    if (!externalResult.ok) {
      throw new Error('expected external manifest to validate');
    }
    expect(externalResult.manifest.kind).toBe('ExternalSecret');

    const kubeYaml = `
apiVersion: v1
kind: Secret
metadata:
  name: kube-secret
`;
    const kubeResult = validateKubernetesSecretYaml(kubeYaml);
    expect(kubeResult.ok).toBe(true);
    if (!kubeResult.ok) {
      throw new Error('expected kubernetes manifest to validate');
    }
    expect(kubeResult.manifest.kind).toBe('Secret');
  });
});
