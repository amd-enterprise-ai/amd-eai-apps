// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

// Browser Library JS extension that counts the notifications a page shows. A
// notification disappears after a few seconds, so whether the user was told
// something once or every few seconds cannot be read from what is on screen at
// any one moment.

// Notifications stay up for seconds; sampling this often cannot miss one.
const SAMPLE_INTERVAL_MS = 200;

async function startCountingNotifications(page) {
  await page.evaluate((intervalMs) => {
    if (window.__notificationLog) return;
    const seen = new WeakSet();
    const texts = [];
    window.__notificationLog = texts;
    setInterval(() => {
      for (const toast of document.querySelectorAll('[data-slot="toast"]')) {
        if (seen.has(toast)) continue;
        seen.add(toast);
        texts.push(toast.textContent ?? '');
      }
    }, intervalMs);
  }, SAMPLE_INTERVAL_MS);
}
startCountingNotifications.rfdoc =
  'Starts counting the notifications this page shows. Does nothing when it is already counting; navigating away stops it.';

async function notificationsShowing(text, page) {
  const shown = await page.evaluate(
    (wanted) =>
      window.__notificationLog === undefined
        ? null
        : window.__notificationLog.filter((entry) => entry.includes(wanted))
            .length,
    text,
  );
  // A count that was never kept is not zero: "told 0 times" must not pass because nothing
  // was counting, or because a navigation reset the page since counting started.
  if (shown === null) {
    throw new Error('Notifications are not being counted on this page');
  }
  return shown;
}
notificationsShowing.rfdoc =
  'Returns how many notifications containing `text` this page has shown since counting started. Fails when this page is not counting.';

module.exports = {
  startCountingNotifications,
  notificationsShowing,
};
