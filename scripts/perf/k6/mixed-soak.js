import exec from "k6/execution";
import { Counter, Rate } from "k6/metrics";

import {
  checkResponse,
  ensureAuthToken,
  envInt,
  requireSampleProxyID,
  graphqlRequest,
  hasGraphqlViewer,
  hasNoGraphqlErrors,
  hasImportDetails,
  importProxies,
  isProxyPage,
  isProxyStatisticsPage,
  parseJSON,
  proxyPoolBatch,
  requestProxyPage,
  requestProxyStatistics,
  resolveAPIBaseURL,
  validationThresholds,
} from "./common.js";

const duration = __ENV.PERF_SOAK_DURATION || "2h";
const writeBatchSize = envInt("PERF_SOAK_PROXY_BATCH_SIZE", 100);

const scenarios = {
  soak_read_proxy_page: {
    executor: "constant-arrival-rate",
    exec: "soakReadProxyPage",
    rate: envInt("PERF_SOAK_RATE_PROXY_PAGE", 20),
    timeUnit: "1s",
    duration,
    preAllocatedVUs: envInt("PERF_SOAK_VUS_PROXY_PAGE", 30),
    maxVUs: envInt("PERF_SOAK_MAX_VUS_PROXY_PAGE", 300),
  },
  soak_graphql_viewer: {
    executor: "constant-arrival-rate",
    exec: "soakGraphqlViewer",
    rate: envInt("PERF_SOAK_RATE_GRAPHQL", 8),
    timeUnit: "1s",
    duration,
    preAllocatedVUs: envInt("PERF_SOAK_VUS_GRAPHQL", 20),
    maxVUs: envInt("PERF_SOAK_MAX_VUS_GRAPHQL", 200),
  },
  soak_proxy_stats: {
    executor: "constant-arrival-rate",
    exec: "soakProxyStatistics",
    rate: envInt("PERF_SOAK_RATE_PROXY_STATS", 4),
    timeUnit: "1s",
    duration,
    preAllocatedVUs: envInt("PERF_SOAK_VUS_PROXY_STATS", 10),
    maxVUs: envInt("PERF_SOAK_MAX_VUS_PROXY_STATS", 100),
  },
  soak_write_add_proxies: {
    executor: "constant-arrival-rate",
    exec: "soakWriteAddProxies",
    rate: envInt("PERF_SOAK_RATE_ADD_PROXIES", 1),
    timeUnit: "1s",
    duration,
    preAllocatedVUs: envInt("PERF_SOAK_VUS_ADD_PROXIES", 8),
    maxVUs: envInt("PERF_SOAK_MAX_VUS_ADD_PROXIES", 80),
  },
};

export const options = {
  scenarios,
  thresholds: {
    ...validationThresholds(scenarios, {
      soak_read_proxy_page: 0.01,
      soak_graphql_viewer: 0.01,
      soak_proxy_stats: 0.01,
      soak_write_add_proxies: 0.02,
    }),
    perf_soak_missing_sample_proxy: ["rate==0"],
    "http_req_duration{scenario:soak_read_proxy_page}": ["p(95)<1000", "p(99)<2200"],
    "http_req_duration{scenario:soak_graphql_viewer}": ["p(95)<1200", "p(99)<2400"],
    "http_req_duration{scenario:soak_proxy_stats}": ["p(95)<1000", "p(99)<2200"],
    "http_req_duration{scenario:soak_write_add_proxies}": ["p(95)<3000", "p(99)<6000"],
  },
};

const submittedProxies = new Counter("perf_soak_submitted_proxies");
const acceptedProxies = new Counter("perf_soak_accepted_proxies");
const missingSampleProxyRate = new Rate("perf_soak_missing_sample_proxy");

export function setup() {
  const apiBase = resolveAPIBaseURL();
  const token = ensureAuthToken();
  const sampleProxyID = requireSampleProxyID(apiBase, token, missingSampleProxyRate);
  return {
    apiBase,
    token,
    sampleProxyID,
  };
}

export function soakReadProxyPage(data) {
  const response = requestProxyPage(data);
  const body = parseJSON(response);
  checkResponse(response, {
    "soak_read_proxy_page: status 200": (r) => r.status === 200,
    "soak_read_proxy_page: proxy page": () => isProxyPage(body),
  });
}

const viewerQuery = `query SoakViewerQuery { viewer { id role proxyCount } }`;

export function soakGraphqlViewer(data) {
  const response = graphqlRequest(data.apiBase, data.token, viewerQuery);
  const body = parseJSON(response);
  checkResponse(response, {
    "soak_graphql_viewer: status 200": (r) => r.status === 200,
    "soak_graphql_viewer: has viewer": () => hasGraphqlViewer(body),
    "soak_graphql_viewer: no errors": () => hasNoGraphqlErrors(body),
  });
}

export function soakProxyStatistics(data) {
  const response = requestProxyStatistics(data);
  const body = parseJSON(response);
  checkResponse(response, {
    "soak_proxy_stats: status 200": (r) => r.status === 200,
    "soak_proxy_stats: statistics page": () => isProxyStatisticsPage(body),
  });
}

export function soakWriteAddProxies(data) {
  const offset = exec.scenario.iterationInTest * writeBatchSize;
  const response = importProxies(
    data.apiBase, data.token, proxyPoolBatch(writeBatchSize, offset), `soak-${__VU}-${__ITER}.txt`,
  );

  const body = parseJSON(response);
  const proxyCount = Number.isFinite(body?.proxyCount) ? body.proxyCount : 0;
  submittedProxies.add(writeBatchSize);
  acceptedProxies.add(proxyCount);

  checkResponse(response, {
    "soak_write_add_proxies: status 200": (r) => r.status === 200,
    "soak_write_add_proxies: response has proxyCount": () => Number.isSafeInteger(body?.proxyCount) &&
      body.proxyCount >= 0 && body.proxyCount <= writeBatchSize,
    "soak_write_add_proxies: response has details": () => hasImportDetails(body, writeBatchSize),
  });
}
