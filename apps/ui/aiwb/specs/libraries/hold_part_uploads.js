// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

// Browser Library JS extension that parks multipart part PUTs until a scenario
// has reached the interaction it wants to observe, then lets them proceed.
// File size is not a clock: on a fast store a multi-part weights file finishes
// before the next keyword runs. Only this page is affected, and closing the
// context ends the hold with it.

const holdsByPage = new WeakMap();

// Playwright hands a URL predicate only the URL, so the method is checked in the handler.
function hasPartNumber(url) {
  return url.searchParams.has('partNumber');
}

async function holdLoRAPartUploads(page) {
  if (holdsByPage.has(page)) {
    throw new Error('LoRA part uploads are already held on this page');
  }
  let openGate;
  const gate = new Promise((resolve) => {
    openGate = resolve;
  });
  const state = { action: 'continue', openGate, matcher: hasPartNumber };
  holdsByPage.set(page, state);
  await page.route(hasPartNumber, async (route) => {
    if (route.request().method() !== 'PUT') {
      await route.fallback();
      return;
    }
    await gate;
    try {
      if (state.action === 'abort') {
        await route.abort();
        return;
      }
      await route.continue();
    } catch {
      // Cancel aborts the in-flight PUT from the page, so the route may already
      // be settled by the time teardown drops the hold.
    }
  });
}
holdLoRAPartUploads.rfdoc =
  'Parks every multipart part PUT from this page until the hold is released or aborted.';

async function settleHold(page, action) {
  const state = holdsByPage.get(page);
  if (!state) return;
  holdsByPage.delete(page);
  state.action = action;
  state.openGate();
  await page.unroute(state.matcher);
}

async function releaseHeldLoRAPartUploads(page) {
  await settleHold(page, 'continue');
}
releaseHeldLoRAPartUploads.rfdoc =
  'Lets parked part PUTs proceed. Does nothing when this page is not holding any.';

async function abortHeldLoRAPartUploads(page) {
  await settleHold(page, 'abort');
}
abortHeldLoRAPartUploads.rfdoc =
  'Drops parked part PUTs so teardown can close the page. Does nothing when this page is not holding any.';

module.exports = {
  holdLoRAPartUploads,
  releaseHeldLoRAPartUploads,
  abortHeldLoRAPartUploads,
};
