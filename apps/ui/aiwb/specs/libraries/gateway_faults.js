// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

// Browser Library JS extension that makes the UI's own API calls fail the way
// a load-shedding gateway does, or come back empty, so specs can observe how
// pages present data that cannot be read or that does not exist on this cluster.
// Only this browser page is affected; the backend and other users keep working.

// Keyed by page so a fault never outlives the browser context that installed it.
const faultsByPage = new WeakMap();

function faultsFor(page) {
  if (!faultsByPage.has(page)) faultsByPage.set(page, new Map());
  return faultsByPage.get(page);
}

async function answerRequestsWithBadGateway(pathPattern, page) {
  const faults = faultsFor(page);
  if (faults.has(pathPattern)) {
    throw new Error(`A gateway fault is already active for ${pathPattern}`);
  }
  const pattern = new RegExp(pathPattern);
  const matcher = (url) => pattern.test(url.pathname);
  matcher.answered = 0;
  await page.route(matcher, (route) => {
    matcher.answered += 1;
    return route.fulfill({
      status: 502,
      contentType: 'text/plain',
      body: 'upstream connect error or disconnect/reset before headers',
    });
  });
  faults.set(pathPattern, matcher);
}
answerRequestsWithBadGateway.rfdoc =
  'Answers every request whose URL path matches the regular expression `pathPattern` with a plain-text 502, as a gateway shedding load does.';

async function stopAnsweringRequestsWithBadGateway(pathPattern, page) {
  const faults = faultsFor(page);
  const matcher = faults.get(pathPattern);
  if (!matcher) {
    throw new Error(`No gateway fault is active for ${pathPattern}`);
  }
  await page.unroute(matcher);
  faults.delete(pathPattern);
}
stopAnsweringRequestsWithBadGateway.rfdoc =
  'Lets requests matching `pathPattern` reach the backend again.';

async function requestsAnsweredWithBadGateway(pathPattern, page) {
  const matcher = faultsFor(page).get(pathPattern);
  if (!matcher || matcher.answered === undefined) {
    throw new Error(`No gateway fault is active for ${pathPattern}`);
  }
  return matcher.answered;
}
requestsAnsweredWithBadGateway.rfdoc =
  'Returns how many requests the active gateway fault for `pathPattern` has answered with a 502.';

async function answerRequestsWithEmptyList(pathPattern, page) {
  const faults = faultsFor(page);
  if (faults.has(pathPattern)) {
    throw new Error(`A fault is already active for ${pathPattern}`);
  }
  const pattern = new RegExp(pathPattern);
  const matcher = (url) => pattern.test(url.pathname);
  await page.route(matcher, (route) =>
    route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ data: [] }),
    }),
  );
  faults.set(pathPattern, matcher);
}
answerRequestsWithEmptyList.rfdoc =
  'Answers every request whose URL path matches the regular expression `pathPattern` with an empty `data` list, as a cluster with nothing to offer does.';

async function holdRequestsFor(pathPattern, milliseconds, page) {
  const faults = faultsFor(page);
  if (faults.has(pathPattern)) {
    throw new Error(`A fault is already active for ${pathPattern}`);
  }
  const pattern = new RegExp(pathPattern);
  const matcher = (url) => pattern.test(url.pathname);
  await page.route(matcher, async (route) => {
    await new Promise((resolve) => setTimeout(resolve, Number(milliseconds)));
    await route.continue().catch(() => {});
  });
  faults.set(pathPattern, matcher);
}
holdRequestsFor.rfdoc =
  'Holds every request whose URL path matches the regular expression `pathPattern` for `milliseconds` before it reaches the backend, as a slow cluster does.';

module.exports = {
  holdRequestsFor,
  answerRequestsWithBadGateway,
  answerRequestsWithEmptyList,
  requestsAnsweredWithBadGateway,
  stopAnsweringRequestsWithBadGateway,
};
