import { check, sleep } from 'k6';
import exec from 'k6/execution';
import http from 'k6/http';

const mode = __ENV.MODE || 'web';
if (!['web', 'chat', 'quiz'].includes(mode)) {
  throw new Error('MODE must be web, chat, or quiz.');
}

function integerOption(name, fallback, min, max) {
  const value = Number(__ENV[name] ?? fallback);
  if (!Number.isInteger(value) || value < min || value > max) {
    throw new Error(`${name} must be an integer between ${min} and ${max}.`);
  }
  return value;
}

const port = integerOption('PORT', 8001, 1, 65535);
const base = `http://127.0.0.1:${port}`;
const web = mode === 'web';
const smoke = __ENV.SMOKE === '1';
const vus = integerOption('USERS', web ? 100 : 1, 1, web ? 2000 : 20);
const hold = integerOption('HOLD_SECONDS', 120, 5, 900);
const course = 'C Programming';
const topic = 'Pointers in C';
const courseQuery = `?course=${encodeURIComponent(course)}`;

const pageRoutes = ['/', '/app.js', '/styles.css'];
const apiRoutes = [
  ['/api/courses', 'courses'],
  [`/api/documents${courseQuery}`, 'documents'],
  [`/api/progress/monitor${courseQuery}`, 'deadlines'],
  [`/api/study-plan${courseQuery}`, 'items'],
];
const aiRoute = mode === 'chat' ? '/api/chat' : '/api/practice/recommend';
const routeName = (route) => route.split('?')[0];
const monitoredRoutes = web ? [...pageRoutes, ...apiRoutes.map(([route]) => routeName(route))] : [aiRoute];
const p95Goal = web ? 1000 : mode === 'chat' ? 30000 : 60000;

export const options = {
  maxRedirects: 0,
  summaryTrendStats: ['min', 'med', 'p(95)', 'p(99)', 'max'],
  scenarios: {
    [mode]: smoke
      ? { executor: 'per-vu-iterations', vus: 1, iterations: 1, maxDuration: '3m' }
      : {
          executor: 'ramping-vus',
          startVUs: 0,
          stages: [
            { duration: '30s', target: vus },
            { duration: `${hold}s`, target: vus },
            { duration: '15s', target: 0 },
          ],
          gracefulRampDown: web ? '10s' : '90s',
          gracefulStop: web ? '10s' : '90s',
        },
  },
  thresholds: {
    'http_req_failed{phase:load}': ['rate<0.01', {
      threshold: 'rate<0.10', abortOnFail: true, delayAbortEval: '15s',
    }],
    'checks{phase:load}': ['rate>0.99'],
    ...Object.fromEntries((smoke ? [] : monitoredRoutes).map((name) => [
      `http_req_duration{phase:load,name:${name}}`, [`p(95)<${p95Goal}`],
    ])),
  },
};

export function setup() {
  const health = http.get(`${base}/health`, { timeout: '5s' });
  if (health.status !== 200 || readJson(health)?.status !== 'ok') {
    throw new Error(`Start TutorFlow FastAPI at ${base} before running this benchmark.`);
  }
}

function readJson(response) {
  try {
    return response.json();
  } catch {
    return null;
  }
}

function params(path) {
  return { tags: { name: routeName(path), phase: 'load' }, timeout: web ? '10s' : '90s' };
}

function assertResponse(path, response, valid) {
  check(response, { [`${routeName(path)} returned a valid response`]: (res) => res.status === 200 && valid(res) }, { phase: 'load' });
}

function webVisit() {
  if (exec.vu.iterationInScenario === 0) {
    assertResponse('/', http.get(`${base}/`, params('/')), (res) => res.body?.includes('TutorFlow'));
    const assets = pageRoutes.slice(1);
    const responses = http.batch(assets.map((path) => ['GET', `${base}${path}`, null, params(path)]));
    assets.forEach((path, index) => assertResponse(path, responses[index], (res) => Boolean(res.body)));
  }

  const next = (exec.vu.idInTest - 1 + exec.vu.iterationInScenario) % apiRoutes.length;
  for (const [path, field] of (smoke ? apiRoutes : [apiRoutes[next]])) {
    assertResponse(path, http.get(`${base}${path}`, params(path)), (res) => {
      const data = readJson(res);
      return data?.status === 'ok' && Array.isArray(data[field]);
    });
  }
  if (!smoke) sleep(3 + Math.random() * 4);
}

function aiVisit() {
  const payload = mode === 'chat'
    ? { course, topic, message: 'Trong C, con tro la gi? Cho mot vi du ngan.' }
    : { course, topic, count: 2, difficulty: 'easy', questionType: 'multiple_choice' };
  const response = http.post(`${base}${aiRoute}`, JSON.stringify(payload), {
    ...params(aiRoute), headers: { 'Content-Type': 'application/json' },
  });
  assertResponse(aiRoute, response, (res) => {
    const data = readJson(res);
    return mode === 'chat'
      ? Boolean(data?.answer?.trim() && data.retrievedSources?.length)
      : data?.status === 'ok' && data.generationMode === 'llm_rag' && data.questions?.length === payload.count;
  });
  if (!smoke) sleep(10 + Math.random() * 10);
}

export default function () {
  if (web) webVisit();
  else aiVisit();
}
