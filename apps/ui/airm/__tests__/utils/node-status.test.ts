// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { getNodeDisplayStatus, NodeStatus } from '@/utils/node-status';

describe('getNodeDisplayStatus', () => {
  it('maps healthy backend statuses to available', () => {
    expect(getNodeDisplayStatus('Ready')).toBe(NodeStatus.AVAILABLE);
    expect(getNodeDisplayStatus('Healthy')).toBe(NodeStatus.AVAILABLE);
    expect(getNodeDisplayStatus('Available')).toBe(NodeStatus.AVAILABLE);
  });

  it('maps explicit unhealthy status', () => {
    expect(getNodeDisplayStatus('Unhealthy')).toBe(NodeStatus.UNHEALTHY);
  });

  it('maps explicit not available status', () => {
    expect(getNodeDisplayStatus('Not available')).toBe(
      NodeStatus.NOT_AVAILABLE,
    );
  });

  it('trims backend status before matching', () => {
    expect(getNodeDisplayStatus('  Healthy  ')).toBe(NodeStatus.AVAILABLE);
  });

  it('defaults unknown statuses to not available', () => {
    expect(getNodeDisplayStatus('Unknown')).toBe(NodeStatus.NOT_AVAILABLE);
  });

  it('falls back to not available when backend status is undefined', () => {
    expect(getNodeDisplayStatus(undefined as any)).toBe(
      NodeStatus.NOT_AVAILABLE,
    );
  });
});
