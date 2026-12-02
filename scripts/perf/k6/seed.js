// Imports the whole proxy pool into the test account's workspace once. The gate
// runs this before its start snapshot, so the read suites have a sample proxy
// and the suites' imports only repeat routes that already exist.
import { check, fail } from "k6";

import {
  ensureAuthToken,
  envInt,
  fetchSampleProxyID,
  hasImportDetails,
  importProxies,
  parseJSON,
  proxyPoolBatch,
  proxyPoolSize,
  resolveAPIBaseURL,
} from "./common.js";

const batchSize = envInt("PERF_SEED_BATCH_SIZE", 5000);

export const options = {
  vus: 1,
  iterations: 1,
  setupTimeout: __ENV.PERF_SEED_MAX_DURATION || "2h",
};

export function setup() {
  const apiBase = resolveAPIBaseURL();
  const token = ensureAuthToken();
  const poolSize = proxyPoolSize();
  // proxyCount includes routes the workspace already had.
  let accepted = 0;
  let blacklisted = 0;

  for (let offset = 0; offset < poolSize; offset += batchSize) {
    const count = Math.min(batchSize, poolSize - offset);
    const response = importProxies(apiBase, token, proxyPoolBatch(count, offset), `seed-${offset}.txt`);
    const body = parseJSON(response);
    const imported = check(response, {
      "seed: status 200": (r) => r.status === 200,
      "seed: import details": () => Number.isSafeInteger(body?.proxyCount) && hasImportDetails(body, count),
    });
    if (!imported) {
      fail(`Seeding failed at pool entry ${offset}: status=${response.status} body=${response.body}`);
    }
    accepted += body.proxyCount;
    blacklisted += body.details.blacklistedCount;
  }

  const seeded = check(fetchSampleProxyID(apiBase, token), {
    "seed: workspace has a sample proxy": (id) => id !== null,
  });
  if (!seeded) {
    fail(
      `No proxy is visible after seeding ${poolSize} pool entries (${blacklisted} blacklisted). ` +
        "Check the pool contents and the blacklist.",
    );
  }
  console.log(`Seeded ${poolSize} pool entries: ${accepted} accepted, ${blacklisted} blacklisted.`);
}

export default function () {}
