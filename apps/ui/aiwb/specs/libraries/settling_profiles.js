// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

// Browser Library JS extension that makes a custom model's profiles read as
// still being prepared, as this browser page sees them. A saved profile settles
// within seconds on a test cluster, too quickly for a spec to observe what the
// profiles list does while it waits, so specs hold real profiles in that state
// instead. Only this browser page is affected; the backend and other users keep
// seeing the profiles as they are.

const CUSTOM_PROFILES_PATH =
  /^\/api\/projects\/[^/]+\/models\/[^/]+\/profiles$/;
const PREPARING = { state: 'Pending', message: '' };

// Keyed by page so the hold never outlives the browser context that installed it.
const holdsByPage = new WeakMap();

async function holdCustomProfilesAsPreparing(page) {
  if (holdsByPage.has(page)) {
    throw new Error(
      'Custom profiles are already held as preparing on this page',
    );
  }
  const hold = { served: 0 };
  holdsByPage.set(page, hold);
  await page.route(
    (url) => CUSTOM_PROFILES_PATH.test(url.pathname),
    async (route) => {
      const response = await route.fetch();
      const body = await response.json();
      for (const profile of body.data ?? []) {
        profile.status = { ...PREPARING };
      }
      await route.fulfill({ response, json: body });
      if (response.ok()) hold.served += 1;
    },
  );
}
holdCustomProfilesAsPreparing.rfdoc =
  'Answers every read of a custom model profiles list with each profile still being prepared.';

async function customProfileListsServed(page) {
  return holdsByPage.get(page)?.served ?? 0;
}
customProfileListsServed.rfdoc =
  'Returns how many profile lists this page has read successfully while profiles are held as preparing.';

module.exports = {
  holdCustomProfilesAsPreparing,
  customProfileListsServed,
};
