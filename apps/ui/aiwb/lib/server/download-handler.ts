// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import { NextRequest, NextResponse } from 'next/server';

import { authenticateRoute, handleError } from '@amdenterpriseai/utils/server';

import { extractApiPath } from './route-utils';
import { validatePathSegments } from './proxy-handler';

export const maxDuration = 3600;

const ERROR_HEADERS = ['Content-Type', 'Retry-After', 'Cache-Control'];
const SUCCESS_HEADERS = [
  'Content-Type',
  'Content-Disposition',
  'Cache-Control',
];

async function downloadHandler(req: NextRequest) {
  try {
    const apiPath = extractApiPath(req);
    const segments = apiPath.split('/').filter(Boolean);
    validatePathSegments(segments);

    const { accessToken } = await authenticateRoute();
    const url = `${process.env.AIRM_API_SERVICE_URL}/v1/${apiPath}`;

    // Create abort controller for cleanup on client disconnect
    const abortController = new AbortController();

    // Listen for client disconnect to cancel upstream fetch
    req.signal.addEventListener(
      'abort',
      () => {
        abortController.abort();
      },
      { once: true },
    );

    const response = await fetch(url, {
      headers: {
        Authorization: `Bearer ${accessToken}`,
      },
      method: 'GET',
      signal: abortController.signal,
    });

    // Only an allowlist of backend headers is forwarded, on errors as well as on success. The body
    // is re-streamed by Next, so the backend's framing headers (Content-Length, Content-Encoding,
    // Transfer-Encoding, Connection) may not describe it, and Set-Cookie has no business crossing
    // this proxy. Retry-After is on the list so a busy refusal tells the client how long to wait,
    // and Cache-Control because the backend uses it to keep sensitive downloads, such as adapter
    // archives, out of caches.
    const headers = new Headers();
    for (const name of response.ok ? SUCCESS_HEADERS : ERROR_HEADERS) {
      const value = response.headers.get(name);
      if (value) {
        headers.set(name, value);
      }
    }

    // Prevents event loop blocking to allow health checks to continue during large downloads
    return new NextResponse(response.body, {
      status: response.status,
      statusText: response.statusText,
      headers,
    });
  } catch (error) {
    return handleError(error);
  }
}

export function GET(req: NextRequest) {
  return downloadHandler(req);
}
