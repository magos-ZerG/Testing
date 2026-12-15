// ЛР 8 — нагрузочный тест ЛР 4 (фиксированная нагрузка, soak) с mock-сервером Telegram в тестовом контуре.
//
// VUS студентов (по умолчанию 50) работают DURATION (по умолчанию 3m). Каждый заранее (setup) привязал Telegram:
// /api/v1/telegram/link -> код -> mock получает "/start <код>" от имени пользователя -> telegram-worker связывает чат.
// Сессия студента: статус привязки -> push задачи с дедлайном (telegram-worker шлёт напоминание через mock)
// -> иногда тестовое сообщение (API вызывает sendMessage синхронно) -> журнал уведомлений -> pull.
// Метрики помечены как в ЛР 4 (testid, phase, load_level, name) — их обрабатывает lab4/scripts/report.py.

import http from 'k6/http';
import { check, sleep } from 'k6';
import exec from 'k6/execution';
import { Counter } from 'k6/metrics';

const BASE = __ENV.BASE_URL || 'http://api:8000';
const MOCK = __ENV.MOCK_URL || 'http://telegram-mock:8000';
const TESTID = __ENV.LAB4_TESTID || 'local';
const VUS = parseInt(__ENV.VUS || '50', 10);
const DURATION = __ENV.DURATION || '3m';
const PASSWORD = 'LoadTest123!';
const TEST_MESSAGE_SHARE = parseFloat(__ENV.TEST_MESSAGE_SHARE || '0.3');

export const options = {
  scenarios: {
    soak: { executor: 'constant-vus', vus: VUS, duration: DURATION, gracefulStop: '30s' },
  },
  setupTimeout: '10m',
  tags: { testid: TESTID },
  thresholds: {
    'http_req_failed{phase:steady}': ['rate<0.01'],
    'http_req_duration{name:telegram_test_message}': ['p(95)<2000'],
  },
};

const sessions = new Counter('lab4_sessions');
const telegramSent = new Counter('lab8_telegram_sent');
const telegramFailed = new Counter('lab8_telegram_failed');

const json = (o) => JSON.stringify(o);
const think = (min, max) => sleep(min + Math.random() * (max - min));

function call(name, method, url, body, token, expect = [200]) {
  const params = {
    headers: Object.assign({ 'Content-Type': 'application/json' }, token ? { Authorization: `Bearer ${token}` } : {}),
    tags: { name, phase: 'steady', load_level: String(VUS), op_kind: 'valid' },
    timeout: '30s',
    responseCallback: http.expectedStatuses(...expect),
  };
  const res = http.request(method, `${BASE}${url}`, body, params);
  check(res, { [`${name}: ${expect.join('/')}`]: (r) => expect.includes(r.status) }, { name });
  return res;
}

function setupCall(name, method, url, body, token) {
  const headers = Object.assign({ 'Content-Type': 'application/json' }, token ? { Authorization: `Bearer ${token}` } : {});
  return http.request(method, url, body, { headers, tags: { name, phase: 'setup', op_kind: 'valid' }, timeout: '60s' });
}

// ---------------------------------------------------------------- setup: students linked to Telegram (mock)
export function setup() {
  const users = [];
  for (let i = 0; i < VUS; i++) {
    const email = `tg-load-${TESTID}-${i}@example.com`.toLowerCase();
    setupCall('register', 'POST', `${BASE}/api/v1/auth/register`, json({ email, password: PASSWORD }));
    const token = setupCall('login', 'POST', `${BASE}/api/v1/auth/login`, json({ email, password: PASSWORD })).json('accessToken');
    const code = setupCall('telegram_link', 'POST', `${BASE}/api/v1/telegram/link`, null, token).json('code');
    const chatId = 600000000 + i;
    setupCall('mock_start', 'POST', `${MOCK}/__mock/updates`, json({ chat_id: chatId, text: `/start ${code}`, username: `student${i}` }));
    users.push({ email, chatId });
  }
  // Wait until telegram-worker has linked everyone (getUpdates long polling).
  const lastToken = setupCall('login', 'POST', `${BASE}/api/v1/auth/login`, json({ email: users[VUS - 1].email, password: PASSWORD })).json('accessToken');
  for (let i = 0; i < 60; i++) {
    if (setupCall('telegram_status', 'GET', `${BASE}/api/v1/telegram/link`, null, lastToken).json('active')) break;
    sleep(1);
  }
  console.log(`setup: ${VUS} students registered and linked to the Telegram mock (testid=${TESTID})`);
  return { users };
}

// ---------------------------------------------------------------- one student session
export default function (data) {
  const user = data.users[(exec.vu.idInTest - 1) % data.users.length];
  const login = call('login', 'POST', '/api/v1/auth/login', json({ email: user.email, password: PASSWORD }));
  if (login.status !== 200) return;
  const token = login.json('accessToken');
  const uid = `${exec.vu.idInTest}-${exec.vu.iterationInScenario}`;

  call('telegram_status', 'GET', '/api/v1/telegram/link', null, token);
  think(1, 3);

  // A task with a deadline in 1..23 h: telegram-worker sends one reminder through the mock.
  const now = new Date();
  const deadline = new Date(now.getTime() + (1 + Math.random() * 22) * 3600 * 1000);
  call('sync_push', 'POST', '/api/v1/sync/push', json({
    topics: [{ clientId: `topic-${uid}`, title: `Load topic ${uid}`, operation: 'CREATE', updatedAt: now.toISOString() }],
    tasks: [{ clientId: `task-${uid}`, topicClientId: `topic-${uid}`, title: `Load task ${uid}`, status: 'PLANNED',
      operation: 'CREATE', deadlineAt: deadline.toISOString(), updatedAt: now.toISOString() }],
  }), token);
  think(2, 4);

  if (Math.random() < TEST_MESSAGE_SHARE) {
    const res = call('telegram_test_message', 'POST', '/api/v1/telegram/test-message', null, token);
    if (res.status === 200 && res.json('status') === 'sent') telegramSent.add(1); else telegramFailed.add(1);
    think(1, 2);
  }
  call('telegram_notifications', 'GET', '/api/v1/telegram/notifications?limit=20', null, token);
  call('sync_pull', 'GET', '/api/v1/sync/pull', null, token);
  sessions.add(1);
  think(3, 6);
}

export function handleSummary(data) {
  return { [`reports/${TESTID}/k6-summary.json`]: JSON.stringify(data, null, 2) };
}
