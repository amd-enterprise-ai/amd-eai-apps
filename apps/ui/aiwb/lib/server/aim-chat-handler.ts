// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

import jsonwebtoken, { type JwtPayload } from 'jsonwebtoken';
import { NextRequest } from 'next/server';

import {
  authenticateRoute,
  handleError,
  RouteError,
} from '@amdenterpriseai/utils/server';

import { getModelCapability, type InferenceCapability } from '@/lib/app/aims';
import { getDeploymentModelKind } from '@/lib/app/deployment-model';
import type { components } from '@/types/api';
import type { ChatBody } from '@/types/chat';

import {
  type DeploymentAccess,
  getCachedAccess,
  setCachedAccess,
} from './authz-cache';
import { transformChatStream } from './chat-stream-transform';
import { validatePathSegments } from './proxy-handler';

type InferenceDeploymentResponse =
  components['schemas']['InferenceDeploymentResponse'];
type AIMResponse = components['schemas']['AIMResponse'];

const AIM_CHAT_PATH_REGEX =
  /^\/api\/ui\/projects\/([^/]+)\/inference\/([^/]+)\/chat$/;

type AimChatTarget = {
  project: string;
  deploymentId: string;
};

// Singleflight: collapses concurrent first-time lookups for the same
// (userId, deploymentId) into a single upstream AIWB authz request.
const inflightAuthz = new Map<string, Promise<DeploymentAccess>>();

function parseAimChatPath(req: NextRequest): AimChatTarget {
  const match = req.nextUrl.pathname.match(AIM_CHAT_PATH_REGEX);
  if (!match) {
    throw new RouteError(400, 'Invalid AIM chat path');
  }
  const project = match[1];
  const deploymentId = match[2];
  validatePathSegments([project, deploymentId]);
  return { project, deploymentId };
}

// Decode-only (no signature verification): `authenticateRoute()` above already
// validates the token via NextAuth/Keycloak and rejects unauthenticated calls,
// so by the time we reach here the token is trusted. We only need `sub` to
// scope the authz cache per user.
function extractUserId(accessToken: string): string {
  const decoded = jsonwebtoken.decode(accessToken) as JwtPayload | null;
  const sub = decoded?.sub;
  if (!sub) {
    throw new RouteError(401, 'Unable to identify caller from access token');
  }
  return sub;
}

function aiwbGet(
  path: string,
  accessToken: string,
  signal: AbortSignal,
): Promise<Response> {
  const url = `${process.env.AIRM_API_SERVICE_URL}${path}`;
  const targetUrl = new URL(url);
  const expectedUrl = new URL(process.env.AIRM_API_SERVICE_URL as string);
  if (targetUrl.origin !== expectedUrl.origin) {
    throw new RouteError(400, 'Invalid path: URL manipulation detected');
  }
  return fetch(url, {
    headers: {
      'Content-Type': 'application/json',
      Authorization: `Bearer ${accessToken}`,
    },
    method: 'GET',
    signal,
  });
}

// Only catalog (base) models carry the tags that distinguish chat from
// transcription or diffusion. Fine-tuned and custom models, and deployments
// whose model name is absent from the catalog, are assumed to serve chat.
async function resolveCapability(
  deployment: InferenceDeploymentResponse,
  accessToken: string,
  signal: AbortSignal,
): Promise<InferenceCapability> {
  const modelName = deployment.spec?.model?.name;
  if (
    !modelName ||
    getDeploymentModelKind(deployment.metadata?.labels ?? {}) !== 'base'
  ) {
    return 'chat';
  }
  const response = await aiwbGet(
    `/v1/inference/models/${encodeURIComponent(modelName)}`,
    accessToken,
    signal,
  );
  if (response.status === 404) {
    return 'chat';
  }
  if (!response.ok) {
    throw new RouteError(response.status, await response.text());
  }
  const model = (await response.json()) as AIMResponse;
  return getModelCapability(model.status?.imageMetadata?.model?.tags);
}

async function resolveDeploymentAccess({
  project,
  deploymentId,
  accessToken,
  signal,
}: {
  project: string;
  deploymentId: string;
  accessToken: string;
  signal: AbortSignal;
}): Promise<DeploymentAccess> {
  const response = await aiwbGet(
    `/v1/projects/${project}/inference/${deploymentId}`,
    accessToken,
    signal,
  );
  if (!response.ok) {
    const body = await response.text();
    throw new RouteError(response.status, body);
  }
  const payload = (await response.json()) as InferenceDeploymentResponse;
  const internalUrl: string | undefined = payload?.endpoints?.internal;
  if (!internalUrl) {
    throw new RouteError(422, 'AIM is not ready for chat');
  }
  const capability = await resolveCapability(payload, accessToken, signal);
  return { internalUrl, capability };
}

function applyInternalUrlOverride(internalUrl: string): string {
  const override = process.env.CHAT_INTERNAL_URL_OVERRIDE;
  return override ? override : internalUrl;
}

async function getDeploymentAccess({
  project,
  deploymentId,
  accessToken,
  userId,
  signal,
}: {
  project: string;
  deploymentId: string;
  accessToken: string;
  userId: string;
  signal: AbortSignal;
}): Promise<DeploymentAccess> {
  const cached = getCachedAccess({ userId, deploymentId });
  if (cached) {
    return cached;
  }
  const key = `${userId}:${deploymentId}`;
  const existing = inflightAuthz.get(key);
  if (existing) {
    return existing;
  }
  const promise = resolveDeploymentAccess({
    project,
    deploymentId,
    accessToken,
    signal,
  })
    .then((access) => {
      setCachedAccess({ userId, deploymentId, ...access });
      return access;
    })
    .finally(() => {
      inflightAuthz.delete(key);
    });
  inflightAuthz.set(key, promise);
  return promise;
}

async function getChatInternalUrl(
  args: Parameters<typeof getDeploymentAccess>[0],
): Promise<string> {
  const { internalUrl, capability } = await getDeploymentAccess(args);
  if (capability !== 'chat') {
    throw new RouteError(422, `This deployment serves ${capability}, not chat`);
  }
  return applyInternalUrlOverride(internalUrl);
}

async function aimChatHandler(req: NextRequest): Promise<Response> {
  try {
    const { project, deploymentId } = parseAimChatPath(req);
    const { accessToken } = await authenticateRoute();
    const userId = extractUserId(accessToken as string);
    // OpenAI-compatible body: snake_case fields are preserved (the /chat path is
    // the camelCase carve-out), so ChatBody keeps them as-is.
    const body = (await req.json()) as ChatBody;
    const internalUrl = await getChatInternalUrl({
      project,
      deploymentId,
      accessToken: accessToken as string,
      userId,
      signal: req.signal,
    });
    const upstream = await fetch(`${internalUrl}/v1/chat/completions`, {
      headers: { 'Content-Type': 'application/json' },
      method: 'POST',
      body: JSON.stringify(body),
      signal: req.signal,
    });
    if (upstream.status !== 200) {
      throw new RouteError(upstream.status, await upstream.text());
    }
    if (!upstream.body) {
      throw new RouteError(502, 'Response body is not readable');
    }
    return transformChatStream(upstream.body);
  } catch (error) {
    return handleError(error);
  }
}

export function POST(req: NextRequest): Promise<Response> {
  return aimChatHandler(req);
}
