package com.z23u184.studymate.app.lab4

import android.app.Activity
import android.database.sqlite.SQLiteDatabase
import android.os.SystemClock
import android.util.Log
import androidx.annotation.StringRes
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createEmptyComposeRule
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performTextInput
import androidx.test.core.app.ActivityScenario
import androidx.test.espresso.Espresso
import androidx.test.ext.junit.runners.AndroidJUnit4
import androidx.test.platform.app.InstrumentationRegistry
import com.z23u184.studymate.app.MainActivity
import com.z23u184.studymate.app.R
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import kotlin.random.Random

/**
 * ЛР 4 — полный пользовательский флоу через настоящий UI приложения под нагрузкой на сервер.
 *
 * Одна итерация = сессия пользователя:
 *   открыть приложение -> войти (вход + синхронизация аккаунта) -> создать тему -> открыть тему ->
 *   создать вопрос -> дождаться подтверждения сервером (очередь синхронизации пуста) ->
 *   вернуться -> выйти из аккаунта -> закрыть приложение -> пауза.
 * Время каждого шага (от действия пользователя до результата на экране) пишется в logcat
 * с тегом LAB4; хостовый экспортер (lab4/app/app_exporter.py) превращает его в метрики Prometheus.
 *
 * Аргументы инструментирования (-e):
 *   lab4_duration_s  — сколько секунд гонять итерации (по умолчанию 300);
 *   lab4_think_scale — множитель пауз «на размышление» (1);
 *   lab4_run_id      — идентификатор прогона (для уникального email и названий).
 */
@RunWith(AndroidJUnit4::class)
class Lab4FullFlowLoadTest {

    @get:Rule
    val compose = createEmptyComposeRule()

    private val args = InstrumentationRegistry.getArguments()
    private val durationMs = (args.getString("lab4_duration_s") ?: "300").toLong() * 1000
    private val thinkScale = (args.getString("lab4_think_scale") ?: "1").toDouble()
    private val runId = (args.getString("lab4_run_id") ?: System.currentTimeMillis().toString())
        .lowercase().replace(Regex("[^a-z0-9-]"), "-")

    private lateinit var activity: Activity
    private var iteration = 0

    @Test
    fun fullUserFlowUnderLoad() {
        val email = "app-$runId@example.com"
        val password = "AppLoad123!"
        var registered = false
        val deadline = SystemClock.elapsedRealtime() + durationMs
        emitInfo("start run=$runId duration_ms=$durationMs")

        while (SystemClock.elapsedRealtime() < deadline) {
            iteration++
            val sessionStart = SystemClock.elapsedRealtime()
            val ok = runCatching { session(email, password, registered) }
                .onFailure { emit("session_error", 0, false, it.javaClass.simpleName) }
                .getOrDefault(false)
            if (ok) registered = true
            emit("session", SystemClock.elapsedRealtime() - sessionStart, ok)
            think(5.0, 10.0) // пользователь закрыл приложение
        }
        emitInfo("finish run=$runId iterations=$iteration")
    }

    /** @return true, если все шаги сессии успешны (шаги выполняются по порядку до первой неудачи). */
    private fun session(email: String, password: String, registered: Boolean): Boolean {
        val topic = "Тема $runId-$iteration"
        val task = "Вопрос $runId-$iteration"
        var scenario: ActivityScenario<MainActivity>? = null
        try {
            val steps = listOf(
                { openApp { scenario = it } },
                { openLoginScreen() },
                { registered || register(email, password) },
                { login(email, password) },
                { createTopic(topic) },
                { openTopic(topic) },
                { createTaskAndWaitForSync(task) },
                { logout() },
            )
            return steps.all { it() }
        } finally {
            scenario?.close()
        }
    }

    /** 1. Открытие приложения (тёплый старт процесса) до экрана тем. */
    private fun openApp(onLaunched: (ActivityScenario<MainActivity>) -> Unit): Boolean {
        val t0 = SystemClock.elapsedRealtime()
        val scenario = ActivityScenario.launch(MainActivity::class.java)
        onLaunched(scenario) // closed by session() even if waiting fails
        scenario.onActivity { activity = it }
        val ok = waitStep("app_open", t0) { onTopics() }
        if (ok) think(1.0, 2.0)
        return ok
    }

    /** 2. Меню -> «Войти». */
    private fun openLoginScreen(): Boolean {
        click(hasContentDescription(s(R.string.open_menu)))
        waitFor { exists(hasText(s(R.string.login)) and hasClickAction()) }
        click(hasText(s(R.string.login)) and hasClickAction())
        waitFor { exists(hasText(s(R.string.register)) and hasClickAction()) }
        return true
    }

    /** 2a. Первая сессия — регистрация через экран регистрации. */
    private fun register(email: String, password: String): Boolean {
        click(hasText(s(R.string.register)) and hasClickAction())
        waitFor { exists(hasText(s(R.string.confirm_password)) and hasSetTextAction()) }
        input(s(R.string.email), email)
        input(s(R.string.password), password)
        input(s(R.string.confirm_password), password)
        think(0.5, 1.0)
        return step("register", { click(hasText(s(R.string.register_action)) and hasClickAction()) }) {
            exists(hasText(s(R.string.register)) and hasClickAction()) && !exists(hasText(s(R.string.confirm_password)))
        }
    }

    /** 3. Вход: от нажатия «Войти» до экрана тем (включает синхронизацию аккаунта). */
    private fun login(email: String, password: String): Boolean {
        input(s(R.string.email), email)
        input(s(R.string.password), password)
        think(0.5, 1.0)
        val ok = step("login", { click(hasText(s(R.string.login)) and hasClickAction()) }, timeoutMs = LONG_STEP_MS) {
            onTopics()
        }
        if (ok) think(2.0, 4.0)
        return ok
    }

    /** 4. Создание темы: от «Сохранить» до появления темы в списке. */
    private fun createTopic(topic: String): Boolean {
        click(hasContentDescription(s(R.string.create_topic)))
        waitFor { exists(hasText(s(R.string.topic_title)) and hasSetTextAction()) }
        input(s(R.string.topic_title), topic)
        think(1.0, 2.0)
        val ok = step("create_topic", { click(hasText(s(R.string.save)) and hasClickAction()) }) {
            exists(hasText(topic)) && onTopics()
        }
        if (ok) think(1.0, 3.0)
        return ok
    }

    /** 5. Открытие темы. */
    private fun openTopic(topic: String): Boolean {
        val ok =
            step("open_topic", { click(hasText(topic)) }) { exists(hasContentDescription(s(R.string.create_task))) }
        if (ok) think(1.0, 2.0)
        return ok
    }

    /** 6–7. Создание вопроса и ожидание подтверждения сервером (очередь синхронизации пуста). */
    private fun createTaskAndWaitForSync(task: String): Boolean {
        click(hasContentDescription(s(R.string.create_task)))
        waitFor { exists(hasText(s(R.string.task_title)) and hasSetTextAction()) }
        input(s(R.string.task_title), task)
        input(s(R.string.task_description), "Нагрузочный тест: итерация $iteration")
        think(1.0, 2.0)
        val saved = SystemClock.elapsedRealtime()
        val created = step("create_task", { click(hasText(s(R.string.save)) and hasClickAction()) }) {
            exists(hasText(task))
        }
        val ok = created &&
            waitPlain("sync_confirmed", saved, LONG_STEP_MS) { pendingSyncCount() == 0 }
        if (ok) think(2.0, 4.0)
        return ok
    }

    /** 8. Назад к темам и выход из аккаунта (выход сначала досинхронизирует данные). */
    private fun logout(): Boolean {
        Espresso.pressBack()
        waitFor { onTopics() }
        click(hasContentDescription(s(R.string.open_menu)))
        waitFor { exists(hasText(s(R.string.logout_from_account)) and hasClickAction()) }
        return step(
            "logout",
            { click(hasText(s(R.string.logout_from_account)) and hasClickAction()) },
            timeoutMs = LONG_STEP_MS,
        ) {
            onTopics() && !exists(hasText(s(R.string.logout_progress)))
        }
    }

    // ---------------------------------------------------------------- шаги и ожидание

    private fun step(
        name: String,
        action: () -> Unit,
        timeoutMs: Long = STEP_TIMEOUT_MS,
        done: () -> Boolean,
    ): Boolean {
        val t0 = SystemClock.elapsedRealtime()
        return try {
            action()
            waitStep(name, t0, timeoutMs, done)
        } catch (e: Throwable) {
            emit(name, SystemClock.elapsedRealtime() - t0, false, e.javaClass.simpleName)
            false
        }
    }

    private fun waitStep(
        name: String,
        t0: Long,
        timeoutMs: Long = STEP_TIMEOUT_MS,
        done: () -> Boolean,
    ): Boolean = try {
        compose.waitUntil(timeoutMs) { runCatching(done).getOrDefault(false) }
        emit(name, SystemClock.elapsedRealtime() - t0, true)
        true
    } catch (e: Throwable) {
        emit(name, SystemClock.elapsedRealtime() - t0, false, e.javaClass.simpleName)
        false
    }

    /** Ожидание без синхронизации с Compose (условие проверяется по БД). */
    private fun waitPlain(name: String, t0: Long, timeoutMs: Long, done: () -> Boolean): Boolean {
        while (SystemClock.elapsedRealtime() - t0 < timeoutMs) {
            if (runCatching(done).getOrDefault(false)) {
                emit(name, SystemClock.elapsedRealtime() - t0, true)
                return true
            }
            SystemClock.sleep(50)
        }
        emit(name, SystemClock.elapsedRealtime() - t0, false, "Timeout")
        return false
    }

    private fun waitFor(timeoutMs: Long = STEP_TIMEOUT_MS, done: () -> Boolean) =
        compose.waitUntil(timeoutMs) { runCatching(done).getOrDefault(false) }

    private fun onTopics() =
        exists(hasContentDescription(s(R.string.create_topic))) && exists(hasText(s(R.string.topics)))

    private fun exists(m: androidx.compose.ui.test.SemanticsMatcher) =
        compose.onAllNodes(m, useUnmergedTree = false).fetchSemanticsNodes().isNotEmpty()

    private fun click(m: androidx.compose.ui.test.SemanticsMatcher) {
        compose.onAllNodes(m)[0].performClick()
    }

    private fun input(label: String, value: String) {
        compose.onAllNodes(hasText(label) and hasSetTextAction())[0].performTextInput(value)
    }

    private fun s(@StringRes id: Int): String = activity.getString(id)

    /** Число неотправленных изменений в очереди синхронизации приложения (Room-файл studymate.db, только чтение). */
    private fun pendingSyncCount(): Int {
        val ctx = InstrumentationRegistry.getInstrumentation().targetContext
        val db = SQLiteDatabase.openDatabase(
            ctx.getDatabasePath("studymate.db").path,
            null,
            SQLiteDatabase.OPEN_READONLY
        )
        try {
            db.rawQuery("SELECT COUNT(*) FROM sync_queue WHERE status IN ('PENDING','PROCESSING','FAILED')", null)
                .use { c -> return if (c.moveToFirst()) c.getInt(0) else 0 }
        } finally {
            db.close()
        }
    }

    private fun think(minS: Double, maxS: Double) {
        SystemClock.sleep(((minS + Random.nextDouble() * (maxS - minS)) * 1000 * thinkScale).toLong())
    }

    // ---------------------------------------------------------------- метрики в logcat

    private fun emit(step: String, ms: Long, ok: Boolean, error: String = "") {
        Log.i(
            TAG,
            "metric step=$step ms=$ms ok=$ok iter=$iteration run=$runId" +
                if (error.isNotEmpty()) " error=$error" else ""
        )
    }

    private fun emitInfo(msg: String) = Log.i(TAG, "info $msg")

    private companion object {
        const val TAG = "LAB4"
        const val STEP_TIMEOUT_MS = 60_000L
        const val LONG_STEP_MS = 120_000L // login / sync / logout include a server round trip
    }
}
