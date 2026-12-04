import http from "k6/http";
import { Rate } from "k6/metrics";

import {
  checkResponse,
  ensureAuthToken,
  envInt,
  requireSampleProxyID,
  graphqlRequest,
  hasGraphqlViewer,
  hasNoGraphqlErrors,
  isProxyPage,
  isProxyStatisticsPage,
  parseJSON,
  requestProxyPage,
  requestProxyStatistics,
  resolveAPIBaseURL,
  authHeaders,
  validationThresholds,
} from "./common.js";

const duration = __ENV.PERF_DURATION || "30m";

const scenarios = {
  rest_proxy_page: {
    executor: "constant-arrival-rate",
    exec: "restProxyPage",
    rate: envInt("PERF_RATE_PROXY_PAGE", 30),
    timeUnit: "1s",
    duration,
    preAllocatedVUs: envInt("PERF_VUS_PROXY_PAGE", 40),
    maxVUs: envInt("PERF_MAX_VUS_PROXY_PAGE", 400),
  },
  rest_proxy_filters: {
    executor: "constant-arrival-rate",
    exec: "restProxyFilters",
    rate: envInt("PERF_RATE_PROXY_FILTERS", 10),
    timeUnit: "1s",
    duration,
    preAllocatedVUs: envInt("PERF_VUS_PROXY_FILTERS", 20),
    maxVUs: envInt("PERF_MAX_VUS_PROXY_FILTERS", 200),
  },
  graphql_dashboard: {
    executor: "constant-arrival-rate",
    exec: "graphqlDashboard",
    rate: envInt("PERF_RATE_DASHBOARD", 10),
    timeUnit: "1s",
    duration,
    preAllocatedVUs: envInt("PERF_VUS_DASHBOARD", 20),
    maxVUs: envInt("PERF_MAX_VUS_DASHBOARD", 200),
  },
  graphql_viewer: {
    executor: "constant-arrival-rate",
    exec: "graphqlViewer",
    rate: envInt("PERF_RATE_GRAPHQL_VIEWER", 10),
    timeUnit: "1s",
    duration,
    preAllocatedVUs: envInt("PERF_VUS_GRAPHQL_VIEWER", 20),
    maxVUs: envInt("PERF_MAX_VUS_GRAPHQL_VIEWER", 200),
  },
  rest_proxy_statistics: {
    executor: "constant-arrival-rate",
    exec: "restProxyStatistics",
    rate: envInt("PERF_RATE_PROXY_STATS", 5),
    timeUnit: "1s",
    duration,
    preAllocatedVUs: envInt("PERF_VUS_PROXY_STATS", 10),
    maxVUs: envInt("PERF_MAX_VUS_PROXY_STATS", 100),
  },
};

export const options = {
  scenarios,
  thresholds: {
    ...validationThresholds(scenarios, {
      rest_proxy_page: 0.01,
      rest_proxy_filters: 0.01,
      graphql_dashboard: 0.01,
      graphql_viewer: 0.01,
      rest_proxy_statistics: 0.01,
    }),
    perf_missing_sample_proxy: ["rate==0"],
    "http_req_duration{scenario:rest_proxy_page}": ["p(95)<900", "p(99)<1800"],
    "http_req_duration{scenario:rest_proxy_filters}": ["p(95)<700", "p(99)<1500"],
    "http_req_duration{scenario:graphql_dashboard}": ["p(95)<900", "p(99)<1800"],
    "http_req_duration{scenario:graphql_viewer}": ["p(95)<1000", "p(99)<2000"],
    "http_req_duration{scenario:rest_proxy_statistics}": ["p(95)<900", "p(99)<1800"],
  },
};

const missingSampleProxyRate = new Rate("perf_missing_sample_proxy");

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

export function restProxyPage(data) {
  const response = requestProxyPage(data);
  const payload = parseJSON(response);
  checkResponse(response, {
    "rest_proxy_page: status 200": (r) => r.status === 200,
    "rest_proxy_page: proxy page": () => isProxyPage(payload),
  });
}

export function restProxyFilters(data) {
  const response = http.get(`${data.apiBase}/proxyFilters`, {
    headers: authHeaders(data.token),
  });
  checkResponse(response, {
    "rest_proxy_filters: status 200": (r) => r.status === 200,
    "rest_proxy_filters: filter arrays": (r) => {
      const body = parseJSON(r);
      return ["countries", "types", "anonymityLevels", "tags"].every((field) => Array.isArray(body?.[field]));
    },
  });
}

// The dashboard page's query, copied from maglane-frontend
// src/app/services/graphql.service.ts (DASHBOARD_QUERY). Keep the two in sync.
// A snapshot older than 30 s triggers at most one cluster-wide rebuild per
// workspace; the request waits at most 2 s for it.
const dashboardQuery = `query DashboardData {
  viewer {
    dashboardView {
      status
      rebuilding
      checkerSettingsPending
      healthOutdated
      collectedAt
      computedAt
      healthCollectedAt
      info {
        totalChecks
        checksThisMonth
        totalScraped
        reputationBreakdown { good neutral poor unknown }
        countryBreakdown { country count }
        judgeValidProxies { judgeUrl eliteProxies anonymousProxies transparentProxies }
      }
      recentProxyChecks(limit: 8) { id ip port responseTime alive latestCheck }
      fastestAliveProxies(limit: 100) {
        id ip port responseTime country reputationLabel reputationScore latestCheck
      }
      aliveCount
      proxyCount
    }
    proxyLimit
    proxyHistory(limit: 168) { count recordedAt }
    proxySnapshots {
      alive { count recordedAt }
      scraped { count recordedAt }
    }
    scrapeSourceCount
  }
}`;

const dashboardStatuses = ["FRESH", "STALE", "PENDING", "FAILED"];

export function graphqlDashboard(data) {
  const response = graphqlRequest(data.apiBase, data.token, dashboardQuery);
  const payload = parseJSON(response);
  const view = payload?.data?.viewer?.dashboardView;
  checkResponse(response, {
    "graphql_dashboard: status 200": (r) => r.status === 200,
    "graphql_dashboard: no errors": () => hasNoGraphqlErrors(payload),
    "graphql_dashboard: snapshot status": () => dashboardStatuses.includes(view?.status),
    "graphql_dashboard: live check figures": () =>
      ["totalChecks", "checksThisMonth"].every((field) => Number.isFinite(view?.info?.[field]) && view.info[field] >= 0),
  });
}

const viewerQuery = `query ViewerPerf { viewer { id role proxyCount } }`;

export function graphqlViewer(data) {
  const response = graphqlRequest(data.apiBase, data.token, viewerQuery);
  const payload = parseJSON(response);
  checkResponse(response, {
    "graphql_viewer: status 200": (r) => r.status === 200,
    "graphql_viewer: no errors": () => hasNoGraphqlErrors(payload),
    "graphql_viewer: has viewer": () => hasGraphqlViewer(payload),
  });
}

export function restProxyStatistics(data) {
  const response = requestProxyStatistics(data);
  const payload = parseJSON(response);
  checkResponse(response, {
    "rest_proxy_statistics: status 200": (r) => r.status === 200,
    "rest_proxy_statistics: statistics page": () => isProxyStatisticsPage(payload),
  });
}
