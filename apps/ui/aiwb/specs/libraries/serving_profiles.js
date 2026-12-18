// Copyright © Advanced Micro Devices, Inc., or its affiliates.
//
// SPDX-License-Identifier: MIT

// Browser Library JS extension that changes which performance metric the
// cluster's inference profiles publish, as this browser page sees them. Test
// clusters do not reliably carry a model whose profiles publish only one
// metric, or none, so specs shape that situation from a real model instead.
// Only this browser page is affected; the backend and other users keep
// seeing the published profiles.

const PROFILES_PATH = /^\/api\/inference\/profiles$/;
// The label aim-engine stamps on a profile naming the model version that
// published it.
const SOURCE_MODEL_LABEL = 'aim.eai.amd.com/source-model';
const EVERY_MODEL = '';

// Keyed by page so a rule never outlives the browser context that installed it.
const metricRulesByPage = new WeakMap();

function metricRuleFor(rules, profile) {
  const sourceModel = profile.metadata?.labels?.[SOURCE_MODEL_LABEL];
  if (sourceModel && rules.has(sourceModel)) return rules.get(sourceModel);
  return rules.get(EVERY_MODEL);
}

function applyMetricRule(profile, metric) {
  if (metric === undefined) return;
  profile.spec = profile.spec ?? {};
  if (metric === '') {
    delete profile.spec.metric;
  } else {
    profile.spec.metric = metric;
  }
}

async function installProfilesRoute(page, rules) {
  await page.route(
    (url) => PROFILES_PATH.test(url.pathname),
    async (route) => {
      const response = await route.fetch();
      const body = await response.json();
      for (const profile of body.data ?? []) {
        applyMetricRule(profile, metricRuleFor(rules, profile));
      }
      await route.fulfill({ response, json: body });
    },
  );
}

async function serveProfilesWithMetric(sourceModel, metric, page) {
  let rules = metricRulesByPage.get(page);
  if (!rules) {
    rules = new Map();
    metricRulesByPage.set(page, rules);
    await installProfilesRoute(page, rules);
  }
  rules.set(sourceModel, metric);
}
serveProfilesWithMetric.rfdoc =
  'Makes every inference profile published by the model version named `sourceModel` publish `metric` instead of its own. ' +
  'An empty `sourceModel` applies to every profile without a more specific rule; an empty `metric` makes the profiles publish no metric at all.';

module.exports = {
  serveProfilesWithMetric,
};
