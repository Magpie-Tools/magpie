import http from "k6/http";
import { check, fail } from "k6";
import { SharedArray } from "k6/data";
import { Rate } from "k6/metrics";

const DEFAULT_PASSWORD = "MaglanePerfPass!123";

// The generated pool uses the RFC 5737 documentation networks. They are never
// routed on the public internet, so checking these routes cannot reach a
// third-party host.
const DOCUMENTATION_NETWORKS = ["192.0.2.", "198.51.100.", "203.0.113."];
const HOSTS_PER_NETWORK = 254;
const DOCUMENTATION_HOSTS = DOCUMENTATION_NETWORKS.length * HOSTS_PER_NETWORK;
const FIRST_PORT = 1024;
const PORT_COUNT = 65535 - FIRST_PORT + 1;
export const MAX_GENERATED_POOL_SIZE = DOCUMENTATION_HOSTS * PORT_COUNT;
const DEFAULT_POOL_SIZE = 10000;

const proxyFixturePath = (__ENV.PERF_PROXY_FIXTURE_FILE || "").trim();
if (proxyFixturePath && (__ENV.PERF_PROXY_POOL_SIZE || "").trim()) {
  throw new Error("Set PERF_PROXY_FIXTURE_FILE or PERF_PROXY_POOL_SIZE, not both");
}
// Loaded once and shared read-only by every VU.
const proxyFixture = proxyFixturePath
  ? new SharedArray("proxy fixture", () => {
    const lines = open(proxyFixturePath).split(/\r?\n/).map((line) => line.trim()).filter((line) => line.length > 0);
    if (lines.length === 0) {
      throw new Error("PERF_PROXY_FIXTURE_FILE must contain at least one proxy");
    }
    return lines;
  })
  : null;
const generatedPoolSize = proxyFixture === null
  ? strictInteger("PERF_PROXY_POOL_SIZE", DEFAULT_POOL_SIZE, 1, MAX_GENERATED_POOL_SIZE)
  : 0;

// One sample per request: true when any check failed. HTTP failures, malformed
// bodies and HTTP-200 application errors each count once.
const invalidResponses = new Rate("perf_invalid_responses");

const DURATION_UNITS = { ms: 0.001, s: 1, m: 60, h: 3600 };

export function envInt(name, fallback) {
  const raw = __ENV[name];
  if (!raw) {
    return fallback;
  }
  const parsed = Number.parseInt(raw, 10);
  if (Number.isNaN(parsed) || parsed <= 0) {
    return fallback;
  }
  return parsed;
}

function strictInteger(name, fallback, min, max) {
  const raw = (__ENV[name] || "").trim();
  if (raw === "") {
    return fallback;
  }
  const value = Number(raw);
  if (!/^\d+$/.test(raw) || !Number.isSafeInteger(value) || value < min || value > max) {
    throw new Error(`${name} must be an integer from ${min} to ${max}`);
  }
  return value;
}

function droppedIterationRatio() {
  if ((__ENV.PERF_MAX_DROPPED_ITERATIONS || "").trim() !== "") {
    throw new Error(
      "PERF_MAX_DROPPED_ITERATIONS was replaced by PERF_MAX_DROPPED_ITERATION_RATIO, " +
        "a fraction of each scenario's scheduled iterations",
    );
  }
  const raw = (__ENV.PERF_MAX_DROPPED_ITERATION_RATIO || "0.001").trim();
  const ratio = Number(raw);
  if (!/^\d+(\.\d+)?$/.test(raw) || !(ratio >= 0 && ratio < 1)) {
    throw new Error("PERF_MAX_DROPPED_ITERATION_RATIO must be a number from 0 up to, but not including, 1");
  }
  return ratio;
}

function durationSeconds(text) {
  const value = String(text).trim();
  const pattern = /(\d+(?:\.\d+)?)(ms|s|m|h)/g;
  let seconds = 0;
  let consumed = 0;
  let match;
  while ((match = pattern.exec(value)) !== null && match.index === consumed) {
    seconds += Number(match[1]) * DURATION_UNITS[match[2]];
    consumed = pattern.lastIndex;
  }
  if (value === "" || consumed !== value.length) {
    throw new Error(`Unsupported duration "${text}"; use values such as 90s, 30m, 24h or 1h30m`);
  }
  return seconds;
}

// Per-scenario gate thresholds. errorBudgets maps each scenario to the share of
// requests that may fail, whether through HTTP errors or invalid content. The
// dropped-iteration budget is a share of the scenario's scheduled arrivals.
export function validationThresholds(scenarios, errorBudgets) {
  const dropRatio = droppedIterationRatio();
  const thresholds = {};
  for (const [name, scenario] of Object.entries(scenarios)) {
    const budget = errorBudgets[name];
    if (!(budget > 0 && budget < 1)) {
      throw new Error(`Scenario ${name} needs an error budget between 0 and 1`);
    }
    const scheduled = scenario.rate * durationSeconds(scenario.duration) / durationSeconds(scenario.timeUnit || "1s");
    thresholds[`perf_invalid_responses{scenario:${name}}`] = [`rate<${budget}`];
    thresholds[`http_req_failed{scenario:${name}}`] = [`rate<${budget}`];
    thresholds[`http_reqs{scenario:${name}}`] = ["count>0"];
    thresholds[`dropped_iterations{scenario:${name}}`] = [`count<=${Math.floor(scheduled * dropRatio + 1e-9)}`];
  }
  return thresholds;
}

// Runs the checks and records one invalid-response sample for the request.
export function checkResponse(response, checks) {
  const valid = check(response, checks);
  invalidResponses.add(!valid);
  return valid;
}

function maglaneSetting(name) {
  return __ENV[`MAGLANE_${name}`] || __ENV[`MAGPIE_${name}`] || "";
}

function envBool(value, fallback) {
  const raw = value.trim().toLowerCase();
  if (!raw) {
    return fallback;
  }
  if (raw === "1" || raw === "true" || raw === "yes" || raw === "on") {
    return true;
  }
  if (raw === "0" || raw === "false" || raw === "no" || raw === "off") {
    return false;
  }
  return fallback;
}

export function resolveAPIBaseURL() {
  const raw = (maglaneSetting("BASE_URL") || "http://localhost:5656").trim().replace(/\/+$/, "");
  return `${raw}/api`;
}

export function authHeaders(token, extra = {}) {
  return {
    Authorization: `Bearer ${token}`,
    ...extra,
  };
}

export function parseJSON(response) {
  if (!response || !response.body) {
    return null;
  }
  try {
    return JSON.parse(response.body);
  } catch (_) {
    return null;
  }
}

function ensureTokenField(response, payload, contextLabel) {
  const ok = check(response, {
    [`${contextLabel}: status ok`]: (r) => r.status >= 200 && r.status < 300,
    [`${contextLabel}: token returned`]: () => typeof payload?.token === "string" && payload.token.length > 0,
  });
  if (!ok) {
    fail(`${contextLabel} failed: status=${response.status} body=${response.body}`);
  }
  return payload.token;
}

export function ensureAuthToken() {
  const token = maglaneSetting("TOKEN").trim();
  if (token) {
    return token;
  }

  const apiBase = resolveAPIBaseURL();
  const password = maglaneSetting("USER_PASSWORD") || DEFAULT_PASSWORD;
  const email = maglaneSetting("USER_EMAIL") || `perf_${Date.now()}@maglane.local`;
  const shouldRegister = envBool(maglaneSetting("REGISTER_IF_MISSING"), true);

  const headers = { headers: { "Content-Type": "application/json" } };
  const loginBody = JSON.stringify({ email, password });
  // A 401 is expected before the first run registers the account.
  const loginResponse = http.post(`${apiBase}/login`, loginBody, {
    ...headers,
    responseCallback: http.expectedStatuses({ min: 200, max: 299 }, 401),
  });

  if (loginResponse.status >= 200 && loginResponse.status < 300) {
    return ensureTokenField(loginResponse, parseJSON(loginResponse), "login");
  }

  if (!shouldRegister) {
    fail(
      `Login failed for ${email} with status ${loginResponse.status}. ` +
        "Set MAGLANE_TOKEN, fix credentials, or enable MAGLANE_REGISTER_IF_MISSING=true.",
    );
  }

  const registerBody = JSON.stringify({ email, password });
  const registerResponse = http.post(`${apiBase}/register`, registerBody, headers);
  if (registerResponse.status >= 200 && registerResponse.status < 300) {
    return ensureTokenField(registerResponse, parseJSON(registerResponse), "register");
  }

  fail(
    `Registration failed for ${email}: status=${registerResponse.status} body=${registerResponse.body}. ` +
      "Set MAGLANE_TOKEN or MAGLANE_USER_EMAIL/MAGLANE_USER_PASSWORD to an existing account. " +
      "Production deployments disable public registration.",
  );
}

export function fetchSampleProxyID(apiBase, token) {
  const response = http.get(`${apiBase}/getProxyPage/1?pageSize=50`, {
    headers: authHeaders(token),
  });
  if (response.status !== 200) {
    return null;
  }
  const payload = parseJSON(response);
  if (!payload || !Array.isArray(payload.proxies) || payload.proxies.length === 0) {
    return null;
  }
  const sampleID = payload.proxies[0]?.id;
  if (!Number.isSafeInteger(sampleID) || sampleID <= 0) {
    return null;
  }
  return sampleID;
}

export function requireSampleProxyID(apiBase, token, missingSampleProxyRate) {
  const sampleProxyID = fetchSampleProxyID(apiBase, token);
  missingSampleProxyRate.add(sampleProxyID === null);
  if (sampleProxyID === null) {
    fail(
      "Statistics workload requires an existing proxy in this workspace. " +
        "Run k6/seed.js with the same account first; run-gate.sh does this.",
    );
  }
  return sampleProxyID;
}

// The proxy list's first request with the default page size and columns. The
// default columns show reputation but no per-protocol health.
export function requestProxyPage(data) {
  return http.get(`${data.apiBase}/getProxyPage/1?pageSize=40&includeHealth=false&includeReputation=true`, {
    headers: authHeaders(data.token),
  });
}

export function isProxyPage(payload) {
  return Array.isArray(payload?.proxies) && Number.isSafeInteger(payload?.total) && payload.total >= 0;
}

// The check-history table's first request on a proxy's detail page.
export function requestProxyStatistics(data) {
  return http.get(
    `${data.apiBase}/proxies/${data.sampleProxyID}/statistics?page=1&page_size=20&sort=checked&order=desc`,
    { headers: authHeaders(data.token) },
  );
}

export function isProxyStatisticsPage(payload) {
  return Array.isArray(payload?.statistics) && Number.isSafeInteger(payload?.total) && payload.total >= 0 &&
    payload.page === 1;
}

export function hasGraphqlViewer(payload) {
  const viewer = payload?.data?.viewer;
  return viewer !== null && typeof viewer === "object" && !Array.isArray(viewer);
}

export function hasNoGraphqlErrors(payload) {
  return payload?.errors === undefined || (Array.isArray(payload.errors) && payload.errors.length === 0);
}

export function hasImportDetails(payload, submittedCount) {
  const details = payload?.details;
  return details !== null && typeof details === "object" && !Array.isArray(details) &&
    details.submittedCount === submittedCount &&
    Number.isSafeInteger(details.parsedCount) && details.parsedCount >= 0 && details.parsedCount <= submittedCount &&
    Number.isSafeInteger(details.blacklistedCount) && details.blacklistedCount >= 0 &&
    details.blacklistedCount <= details.parsedCount &&
    Number.isFinite(details.processingMs) && details.processingMs >= 0;
}

export function graphqlRequest(apiBase, token, query, variables = {}) {
  return http.post(
    `${apiBase}/graphql`,
    JSON.stringify({ query, variables }),
    {
      headers: authHeaders(token, { "Content-Type": "application/json" }),
    },
  );
}

export function proxyPoolSize() {
  return proxyFixture === null ? generatedPoolSize : proxyFixture.length;
}

function proxyPoolEntry(index) {
  const position = index % proxyPoolSize();
  if (proxyFixture !== null) {
    return proxyFixture[position];
  }
  const host = position % DOCUMENTATION_HOSTS;
  const network = DOCUMENTATION_NETWORKS[Math.floor(host / HOSTS_PER_NETWORK)];
  const port = FIRST_PORT + Math.floor(position / DOCUMENTATION_HOSTS);
  return `${network}${(host % HOSTS_PER_NETWORK) + 1}:${port}`;
}

// Consecutive entries from the finite proxy pool, wrapping at its end. The
// gate seeds the whole pool first, so suite imports repeat existing routes.
export function proxyPoolBatch(size, offset) {
  const lines = [];
  for (let i = 0; i < size; i += 1) {
    lines.push(proxyPoolEntry(offset + i));
  }
  return lines.join("\n");
}

export function importProxies(apiBase, token, proxies, filename) {
  return http.post(
    `${apiBase}/addProxies`,
    { file: http.file(proxies, filename, "text/plain") },
    { headers: authHeaders(token) },
  );
}
