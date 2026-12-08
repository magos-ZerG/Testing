package com.z23u184.studymate.app.e2e

import android.content.ContentProvider
import android.content.ContentValues
import android.database.Cursor
import android.net.Uri
import android.os.Bundle
import com.z23u184.studymate.data.db.entity.SyncTrigger
import com.z23u184.studymate.data.network.AuthSessionManager
import com.z23u184.studymate.data.session.LocalStudyDataCleaner
import com.z23u184.studymate.data.session.SessionPreferencesDataSource
import com.z23u184.studymate.data.sync.StudyDataSyncCoordinator
import com.z23u184.studymate.domain.DomainResult
import com.z23u184.studymate.domain.model.TaskId
import com.z23u184.studymate.domain.model.TopicId
import com.z23u184.studymate.domain.model.UserMode
import com.z23u184.studymate.domain.usecase.CreateTaskUseCase
import com.z23u184.studymate.domain.usecase.CreateTopicUseCase
import com.z23u184.studymate.domain.usecase.GetTaskByIdUseCase
import com.z23u184.studymate.domain.usecase.GetTopicByIdUseCase
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runBlocking
import org.koin.core.Koin
import org.koin.core.context.GlobalContext

class Lab2E2eBridgeProvider : ContentProvider() {
    override fun onCreate(): Boolean = true

    /** E2E command name -> handler; every handler returns the reply payload. */
    private val commands: Map<String, suspend (Koin, Bundle?) -> Bundle> = mapOf(
        "reset" to { koin, _ -> reset(koin) },
        "registerLogin" to ::registerLogin,
        "createTopic" to ::createTopic,
        "createTask" to ::createTask,
        "logout" to { koin, _ -> logout(koin) },
        "login" to ::login,
        "getTopic" to ::getTopic,
        "getTask" to ::getTask,
    )

    // The bridge reports ANY failure of the app to the host-side test as {"ok": false, "error": ...}
    // instead of crashing the test process, so a generic catch is intended here.
    @Suppress("TooGenericExceptionCaught")
    override fun call(method: String, arg: String?, extras: Bundle?): Bundle = try {
        val handler = commands[method] ?: error("Unknown E2E command: $method")
        runBlocking(Dispatchers.IO) { handler(GlobalContext.get(), extras) }.apply { putBoolean("ok", true) }
    } catch (failure: Exception) {
        Bundle().apply {
            putBoolean("ok", false)
            putString("error", "${failure.javaClass.simpleName}: ${failure.message}")
        }
    }

    private suspend fun reset(koin: Koin): Bundle {
        val preferences = koin.get<SessionPreferencesDataSource>()
        preferences.clearTokens()
        preferences.setAuthorizedUserId(null)
        preferences.setUserMode(UserMode.LOCAL)
        preferences.clearLastSyncAtEpochMs()
        preferences.setLastSuccessfulSyncAtEpochMs(null)
        koin.get<LocalStudyDataCleaner>().clearAccountStudyData()
        return Bundle()
    }

    private suspend fun registerLogin(koin: Koin, extras: Bundle?): Bundle {
        val auth = koin.get<AuthSessionManager>()
        auth.register(extras.required("email"), extras.required("password"))
        auth.login(extras.required("email"), extras.required("password"))
        ensureSynced(koin.get(), SyncTrigger.LOGIN)
        return Bundle()
    }

    private suspend fun createTopic(koin: Koin, extras: Bundle?): Bundle {
        val topic = koin.get<CreateTopicUseCase>()(extras.required("title")).valueOrThrow()
        ensureSynced(koin.get(), SyncTrigger.AFTER_MUTATION)
        return Bundle().apply { putString("id", topic.id.value) }
    }

    private suspend fun createTask(koin: Koin, extras: Bundle?): Bundle {
        val task = koin.get<CreateTaskUseCase>()(
            topicId = TopicId(extras.required("topicId")),
            title = extras.required("title"),
            description = extras.required("description"),
        ).valueOrThrow()
        ensureSynced(koin.get(), SyncTrigger.AFTER_MUTATION)
        return Bundle().apply { putString("id", task.id.value) }
    }

    private suspend fun logout(koin: Koin): Bundle {
        koin.get<AuthSessionManager>().logout()
        return Bundle()
    }

    private suspend fun login(koin: Koin, extras: Bundle?): Bundle {
        koin.get<AuthSessionManager>().login(extras.required("email"), extras.required("password"))
        ensureSynced(koin.get(), SyncTrigger.LOGIN)
        return Bundle()
    }

    private suspend fun getTopic(koin: Koin, extras: Bundle?): Bundle {
        val topic = koin.get<GetTopicByIdUseCase>()(TopicId(extras.required("id")))
        return Bundle().apply {
            putBoolean("found", topic != null)
            topic?.let { putString("title", it.title) }
        }
    }

    private suspend fun getTask(koin: Koin, extras: Bundle?): Bundle {
        val task = koin.get<GetTaskByIdUseCase>()(TaskId(extras.required("id")))
        return Bundle().apply {
            putBoolean("found", task != null)
            task?.let {
                putString("title", it.title)
                putString("description", it.description)
                putString("topicId", it.topicId.value)
            }
        }
    }

    private fun Bundle?.required(name: String): String =
        requireNotNull(this?.getString(name)) { "Missing E2E argument: $name" }

    private suspend fun ensureSynced(sync: StudyDataSyncCoordinator, trigger: SyncTrigger) {
        val result = sync.syncNow(trigger)
        check(result.failedCount == 0) { "Synchronization failed: ${result.failedCount} records" }
    }

    private fun <T> DomainResult<T>.valueOrThrow(): T = when (this) {
        is DomainResult.Success -> value
        is DomainResult.Failure -> error("Application operation failed: $error")
    }

    override fun query(
        uri: Uri,
        projection: Array<out String>?,
        selection: String?,
        selectionArgs: Array<out String>?,
        sortOrder: String?,
    ): Cursor? = throw UnsupportedOperationException("Use call()")

    override fun getType(uri: Uri): String? = null
    override fun insert(uri: Uri, values: ContentValues?): Uri? = throw UnsupportedOperationException("Use call()")
    override fun delete(uri: Uri, selection: String?, selectionArgs: Array<out String>?): Int =
        throw UnsupportedOperationException("Use call()")
    override fun update(uri: Uri, values: ContentValues?, selection: String?, selectionArgs: Array<out String>?): Int =
        throw UnsupportedOperationException("Use call()")
}
