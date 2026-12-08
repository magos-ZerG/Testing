// ЛР 4 — нагрузочное тестирование StudyMate API.
//
// Каждый виртуальный пользователь (VU) имитирует студента с мобильным приложением:
//   логин -> профиль -> синхронизация (pull) -> создаёт тему и задачи -> думает ->
//   обновляет задачу и пишет решение -> иногда прикладывает файл и скачивает его ->
//   pull изменений -> иногда удаляет старую тему -> refresh токена -> logout -> пауза.
// Между действиями — случайное «время на размышление» (think time).
//
// Сценарии (env SCENARIO):
//   ramp   — ступенчатое увеличение нагрузки (LEVELS, STEP): ищем точку отказа и зону стабильной работы;
//   stress — нормальная нагрузка -> перегруз -> нормальная нагрузка: время восстановления;
//   soak   — стабильная нагрузка VUS в течение DURATION: потребление ресурсов;
//            с ERROR_RATE=0.1 / 0.2 — доля внештатных (ошибочных) операций пользователей.
//
// Все метрики помечены тегами testid (прогон), load_level (текущее число пользователей по профилю)
// и phase (фаза сценария) — по ним Grafana строит графики «по времени» и «по числу пользователей».

import http from 'k6/http';
import { check, sleep } from 'k6';
import exec from 'k6/execution';
import { Counter, Gauge } from 'k6/metrics';

const BASE = __ENV.BASE_URL || 'http://api:8000';
const SCENARIO = (__ENV.SCENARIO || 'ramp').toLowerCase();
const ERROR_RATE = Math.min(Math.max(parseFloat(__ENV.ERROR_RATE || '0') || 0, 0), 0.9);
const THINK_SCALE = parseFloat(__ENV.THINK_SCALE || '1') || 1;
const TESTID = __ENV.LAB4_TESTID || 'local';
const PASSWORD = 'LoadTest123!';
const ATTACHMENT = 'x'.repeat(16 * 1024); // 16 КиБ «конспект»

const env = (name, def) => (__ENV[name] && __ENV[name] !== '' ? __ENV[name] : def);

function parseDuration(s) {
  const m = String(s).trim().match(/^(\d+(?:\.\d+)?)(ms|s|m|h)$/);
  if (!m) throw new Error(`bad duration: ${s}`);
  return parseFloat(m[1]) * { ms: 1, s: 1000, m: 60000, h: 3600000 }[m[2]];
}

// --- Профили нагрузки. level — число пользователей, к которому относится отрезок (для тега load_level).
function buildStages() {
  if (SCENARIO === 'ramp') {
    const levels = env('LEVELS', '10,25,50,75,100,150,200,300').split(',').map((x) => parseInt(x, 10));
    const step = env('STEP', '90s');
    const st = [];
    for (const l of levels) {
      st.push({ duration: '15s', target: l, level: l, phase: 'ramp-up' });
      st.push({ duration: step, target: l, level: l, phase: 'plateau' });
    }
    st.push({ duration: '15s', target: 0, level: 0, phase: 'ramp-down' });
    return st;
  }
  if (SCENARIO === 'stress') {
    const base = parseInt(env('BASE_VUS', '30'), 10);
    const peak = parseInt(env('PEAK_VUS', '300'), 10);
    return [
      // ~5 мин: 10 с + 1 мин + 10 с + 1.5 мин + 5 с + 2 мин + 10 с
      { duration: '10s', target: base, level: base, phase: 'warmup' },
      { duration: env('BASELINE_DURATION', '1m'), target: base, level: base, phase: 'baseline' },
      { duration: '10s', target: peak, level: peak, phase: 'overload' },
      { duration: env('PEAK_DURATION', '90s'), target: peak, level: peak, phase: 'overload' },
      { duration: '5s', target: base, level: base, phase: 'recovery' },
      { duration: env('RECOVERY_DURATION', '2m'), target: base, level: base, phase: 'recovery' },
      { duration: '10s', target: 0, level: 0, phase: 'ramp-down' },
    ];
  }
  if (SCENARIO === 'soak') {
    const vus = parseInt(env('VUS', '80'), 10);
    return [
      { duration: '30s', target: vus, level: vus, phase: 'warmup' },
      { duration: env('DURATION', '5m'), target: vus, level: vus, phase: 'steady' },
      { duration: '10s', target: 0, level: 0, phase: 'ramp-down' },
    ];
  }
  throw new Error(`unknown SCENARIO=${SCENARIO} (ramp|stress|soak)`);
}

const STAGES = buildStages();
const MAX_VUS = Math.max(...STAGES.map((s) => s.target));
const STAGE_ENDS = (() => {
  let acc = 0;
  return STAGES.map((s) => (acc += parseDuration(s.duration)));
})();

export const options = {
  scenarios: {
    [SCENARIO]: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: STAGES.map(({ duration, target }) => ({ duration, target })),
      gracefulRampDown: '30s',
      gracefulStop: '30s',
    },
  },
  setupTimeout: '15m',
  teardownTimeout: '1m',
  // Пороговые значения — критерий «стабильной работы», результат попадает в summary.
  thresholds: {
    'http_req_failed{phase:plateau}': [{ threshold: 'rate<0.01', abortOnFail: false }],
    'http_req_duration{op_kind:valid}': ['p(95)<2000'],
  },
  tags: { testid: TESTID },
};

// Внештатные операции, выполненные «пользователями» (ожидаемые 4xx).
const invalidOps = new Counter('lab4_invalid_ops');
// Неожиданные ответы бизнес-логики (например, push не применился).
const logicErrors = new Counter('lab4_logic_errors');
// Завершённые пользовательские сессии.
const sessions = new Counter('lab4_sessions');
// Время старта сценария и время последней итерации (unix, с): по ним Grafana считает длительность
// прогона и средний RPS за весь прогон, независимо от начала окна дашборда.
const runStart = new Gauge('lab4_run_start_ts');
const runClock = new Gauge('lab4_run_clock_ts');

function currentStage() {
  const t = Date.now() - exec.scenario.startTime;
  for (let i = 0; i < STAGES.length; i++) if (t < STAGE_ENDS[i]) return STAGES[i];
  return STAGES[STAGES.length - 1];
}

function tagLoad() {
  const st = currentStage();
  exec.vu.metrics.tags.load_level = String(st.level);
  exec.vu.metrics.tags.phase = st.phase;
}

function think(min, max) {
  sleep((min + Math.random() * (max - min)) * THINK_SCALE);
}

const json = (obj) => JSON.stringify(obj);
const nowIso = (offsetMs = 0) => new Date(Date.now() + offsetMs).toISOString();

// Единая обёртка над запросом: тег операции, ожидаемые статусы (определяют success/failure).
function call(name, method, url, body, params, { invalid = false, expect = [200] } = {}) {
  tagLoad();
  const p = Object.assign({ timeout: '30s' }, params || {});
  p.headers = Object.assign({ 'Content-Type': 'application/json' }, p.headers || {});
  p.tags = Object.assign({ name, op_kind: invalid ? 'invalid' : 'valid' }, p.tags || {});
  p.responseCallback = http.expectedStatuses(...expect);
  const res = http.request(method, `${BASE}${url}`, body, p);
  if (invalid) invalidOps.add(1, { name });
  check(res, { [`${name}: status ${expect.join('/')}`]: (r) => expect.includes(r.status) }, { name });
  return res;
}

// Решаем, выполнит ли пользователь эту операцию ошибочно.
const goesWrong = () => ERROR_RATE > 0 && Math.random() < ERROR_RATE;

// ---------------------------------------------------------------- setup: пул зарегистрированных пользователей
export function setup() {
  const users = [];
  for (let i = 0; i < MAX_VUS; i++) users.push(`lt-${TESTID}-${i}@example.com`.toLowerCase());
  const chunk = 8; // регистрация = bcrypt, не перегружаем стенд до старта сценария
  for (let i = 0; i < users.length; i += chunk) {
    const reqs = users.slice(i, i + chunk).map((email) => ({
      method: 'POST',
      url: `${BASE}/api/v1/auth/register`,
      body: json({ email, password: PASSWORD }),
      params: {
        headers: { 'Content-Type': 'application/json' },
        tags: { name: 'register', phase: 'setup', op_kind: 'valid' },
        timeout: '60s',
        responseCallback: http.expectedStatuses(200, 409),
      },
    }));
    http.batch(reqs);
  }
  console.log(`setup: ${users.length} users registered for testid=${TESTID}, scenario=${SCENARIO}, error_rate=${ERROR_RATE}`);
  return { users };
}

// Состояние VU между итерациями (как локальная БД приложения).
const state = { since: null, topics: [], seq: 0 };

// ---------------------------------------------------------------- одна пользовательская сессия
export default function (data) {
  runStart.add(exec.scenario.startTime / 1000);
  runClock.add(Date.now() / 1000);
  const email = data.users[(exec.vu.idInTest - 1) % data.users.length];
  const uid = `${exec.vu.idInTest}-${exec.vu.iterationInScenario}`;

  // 1. Логин (иногда — с опечаткой в пароле, затем повторный ввод).
  if (goesWrong()) {
    call('login', 'POST', '/api/v1/auth/login', json({ email, password: 'wrong-password' }), null, { invalid: true, expect: [401] });
    think(1, 2);
  }
  const login = call('login', 'POST', '/api/v1/auth/login', json({ email, password: PASSWORD }));
  if (login.status !== 200) {
    think(3, 6);
    return;
  }
  let tokens = login.json();
  const auth = () => ({ headers: { Authorization: `Bearer ${tokens.accessToken}` } });
  think(0.5, 1.5);

  // 2. Профиль (иногда — с протухшим/битым токеном).
  if (goesWrong()) {
    call('me', 'GET', '/api/v1/auth/me', null, { headers: { Authorization: 'Bearer broken.token.value' } }, { invalid: true, expect: [401] });
  } else {
    call('me', 'GET', '/api/v1/auth/me', null, auth());
  }

  // 3. Синхронизация при открытии приложения.
  pull(auth);
  think(2, 5);

  // 4. Создание темы и двух задач (ошибочно — без обязательного title).
  const topicId = `topic-${uid}`;
  const taskA = `task-${uid}-a`;
  const taskB = `task-${uid}-b`;
  let created = false;
  if (goesWrong()) {
    call('push_create', 'POST', '/api/v1/sync/push',
      json({ topics: [{ clientId: topicId, operation: 'CREATE', updatedAt: nowIso() }] }), auth(), { invalid: true, expect: [422] });
  } else {
    const r = call('push_create', 'POST', '/api/v1/sync/push', json({
      topics: [{ clientId: topicId, title: `Предмет ${uid}`, operation: 'CREATE', updatedAt: nowIso() }],
      tasks: [
        { clientId: taskA, topicClientId: topicId, title: 'Прочитать главу', description: 'Конспект главы 3', status: 'PLANNED', operation: 'CREATE', updatedAt: nowIso(1) },
        { clientId: taskB, topicClientId: topicId, title: 'Решить задачи', description: 'Номера 1-10', status: 'PLANNED', operation: 'CREATE', updatedAt: nowIso(2) },
      ],
    }), auth());
    created = r.status === 200 && applied(r, 'topics') && applied(r, 'tasks');
    if (created) state.topics.push(topicId);
  }
  think(3, 6);

  // 5. Обновление задачи + решение (ошибочно — недопустимый статус задачи).
  if (created) {
    if (goesWrong()) {
      call('push_update', 'POST', '/api/v1/sync/push', json({
        tasks: [{ clientId: taskA, topicClientId: topicId, title: 'Прочитать главу', status: 'ALMOST_DONE', operation: 'UPDATE', updatedAt: nowIso(10) }],
      }), auth(), { invalid: true, expect: [422] });
    } else {
      const r = call('push_update', 'POST', '/api/v1/sync/push', json({
        tasks: [{ clientId: taskA, topicClientId: topicId, title: 'Прочитать главу', description: 'Готово', status: 'DONE', operation: 'UPDATE', updatedAt: nowIso(10) }],
        solutions: [{ clientId: `sol-${uid}`, taskClientId: taskB, content: 'Решение: 1) ... 2) ... 3) ...', operation: 'CREATE', updatedAt: nowIso(11) }],
      }), auth());
      applied(r, 'tasks');
    }
    think(1, 3);
  }

  // 6. Примерно в трети сессий — вложение: метаданные -> загрузка файла -> скачивание.
  if (created && Math.random() < 0.3) attachmentFlow(auth, taskB, uid);

  // 7. Повторная синхронизация.
  pull(auth);
  think(2, 4);

  // 8. Иногда пользователь удаляет старую тему (каскадно удаляются задачи/решения).
  if (state.topics.length > 3 && Math.random() < 0.5) {
    const old = state.topics.shift();
    const r = call('push_delete', 'POST', '/api/v1/sync/push',
      json({ topics: [{ clientId: old, operation: 'DELETE', updatedAt: nowIso(20) }] }), auth());
    applied(r, 'topics');
    think(1, 2);
  }

  // 9. Обновление токена (ошибочно — с битым refresh-токеном) и выход.
  if (goesWrong()) {
    call('refresh', 'POST', '/api/v1/auth/refresh', json({ refreshToken: 'definitely-not-a-valid-token' }), null, { invalid: true, expect: [401] });
  } else {
    const r = call('refresh', 'POST', '/api/v1/auth/refresh', json({ refreshToken: tokens.refreshToken }));
    if (r.status === 200) tokens = r.json();
  }
  call('logout', 'POST', '/api/v1/auth/logout', json({ refreshToken: tokens.refreshToken }));
  sessions.add(1);

  // 10. Пользователь закрыл приложение.
  think(5, 10);
}

function pull(auth) {
  if (goesWrong()) {
    // Клиент прислал время без часового пояса -> 400.
    call('pull', 'GET', '/api/v1/sync/pull?since=2024-01-01T00:00:00', null, auth(), { invalid: true, expect: [400] });
    return;
  }
  const q = state.since ? `?since=${encodeURIComponent(state.since)}` : '';
  const r = call('pull', 'GET', `/api/v1/sync/pull${q}`, null, auth());
  if (r.status === 200) state.since = r.json('nextSince');
}

function attachmentFlow(auth, taskClientId, uid) {
  const r = call('push_attachment', 'POST', '/api/v1/sync/push', json({
    attachmentsMetadata: [{
      clientId: `att-${uid}`, ownerType: 'TASK_DESCRIPTION', ownerTaskClientId: taskClientId,
      fileName: 'notes.txt', mimeType: 'text/plain', sizeBytes: ATTACHMENT.length, operation: 'CREATE', updatedAt: nowIso(30),
    }],
  }), auth());
  if (r.status !== 200 || !applied(r, 'attachmentsMetadata')) return;
  const attId = r.json('attachmentsMetadata.0.remoteId');
  think(1, 2);

  const wrong = goesWrong();
  const target = wrong ? 'no-such-attachment' : attId;
  const body = { file: http.file(ATTACHMENT, 'notes.txt', 'text/plain') };
  tagLoad();
  const up = http.post(`${BASE}/api/v1/attachments/${target}/upload`, body, {
    headers: auth().headers,
    timeout: '30s',
    tags: { name: 'upload', op_kind: wrong ? 'invalid' : 'valid' },
    responseCallback: http.expectedStatuses(wrong ? 404 : 200),
  });
  if (wrong) invalidOps.add(1, { name: 'upload' });
  check(up, { [`upload: status ${wrong ? 404 : 200}`]: (x) => x.status === (wrong ? 404 : 200) }, { name: 'upload' });
  think(1, 3);

  if (!wrong && up.status === 200) {
    const dl = call('download', 'GET', `/api/v1/attachments/${attId}/download`, null, auth());
    check(dl, { 'download: same size': (x) => x.body && x.body.length === ATTACHMENT.length });
  }
}

function applied(res, section) {
  let ok = false;
  try {
    const rows = res.json(section);
    ok = Array.isArray(rows) && rows.length > 0 && rows.every((x) => x.status === 'APPLIED');
  } catch (_) {
    ok = false;
  }
  if (!ok && res.status === 200) logicErrors.add(1, { section });
  return ok;
}

export function handleSummary(data) {
  const out = `reports/${TESTID}/k6-summary.json`;
  return {
    [out]: JSON.stringify(data, null, 2),
    stdout: `\nk6 summary saved to lab4/${out}\n` +
      `requests: ${data.metrics.http_reqs ? data.metrics.http_reqs.values.count : 0}, ` +
      `failed rate: ${data.metrics.http_req_failed ? (data.metrics.http_req_failed.values.rate * 100).toFixed(2) : 0}%\n`,
  };
}
