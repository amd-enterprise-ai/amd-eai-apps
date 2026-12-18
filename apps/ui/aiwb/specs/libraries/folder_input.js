// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

// Browser Library JS extension for `webkitdirectory` inputs. Playwright requires the directory
// itself for those inputs, but `Upload File By Selector` expands a directory into its files
// before sending, which Playwright rejects.

async function selectFolderInInput(selector, folder, page) {
  await page.locator(selector).setInputFiles(folder);
}
selectFolderInInput.rfdoc =
  'Hands a local directory to the webkitdirectory input matched by selector.';

module.exports = { selectFolderInInput };
