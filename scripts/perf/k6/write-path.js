import exec from "k6/execution";
import { Counter } from "k6/metrics";

import {
  checkResponse,
  ensureAuthToken,
  envInt,
  hasImportDetails,
  importProxies,
  parseJSON,
  proxyPoolBatch,
  resolveAPIBaseURL,
  validationThresholds,
} from "./common.js";

const duration = __ENV.PERF_DURATION || "30m";
const batchSize = envInt("PERF_PROXY_BATCH_SIZE", 250);

const scenarios = {
  write_add_proxies: {
    executor: "constant-arrival-rate",
    exec: "writeAddProxies",
    rate: envInt("PERF_RATE_ADD_PROXIES", 2),
    timeUnit: "1s",
    duration,
    preAllocatedVUs: envInt("PERF_VUS_ADD_PROXIES", 10),
    maxVUs: envInt("PERF_MAX_VUS_ADD_PROXIES", 80),
  },
};

export const options = {
  scenarios,
  thresholds: {
    ...validationThresholds(scenarios, { write_add_proxies: 0.02 }),
    "http_req_duration{scenario:write_add_proxies}": ["p(95)<2500", "p(99)<5000"],
  },
};

const submittedProxies = new Counter("perf_submitted_proxies");
const acceptedProxies = new Counter("perf_accepted_proxies");

export function setup() {
  return {
    apiBase: resolveAPIBaseURL(),
    token: ensureAuthToken(),
  };
}

export function writeAddProxies(data) {
  const offset = exec.scenario.iterationInTest * batchSize;
  const response = importProxies(
    data.apiBase, data.token, proxyPoolBatch(batchSize, offset), `proxies-${__VU}-${__ITER}.txt`,
  );

  const body = parseJSON(response);
  const proxyCount = Number.isFinite(body?.proxyCount) ? body.proxyCount : 0;

  submittedProxies.add(batchSize);
  acceptedProxies.add(proxyCount);

  checkResponse(response, {
    "write_add_proxies: status 200": (r) => r.status === 200,
    "write_add_proxies: response has proxyCount": () => Number.isSafeInteger(body?.proxyCount) &&
      body.proxyCount >= 0 && body.proxyCount <= batchSize,
    "write_add_proxies: response has details": () => hasImportDetails(body, batchSize),
  });
}
