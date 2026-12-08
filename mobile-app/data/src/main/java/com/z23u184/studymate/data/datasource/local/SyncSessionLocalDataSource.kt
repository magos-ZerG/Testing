package com.z23u184.studymate.data.datasource.local

import com.z23u184.studymate.data.db.dao.SyncSessionDao
import com.z23u184.studymate.data.db.entity.SyncSessionEntity
import com.z23u184.studymate.data.db.entity.SyncSessionStatus
import com.z23u184.studymate.data.sync.SyncResult

class SyncSessionLocalDataSource(private val dao: SyncSessionDao) {
    suspend fun insert(session: SyncSessionEntity): Long = dao.insert(session)

    /** The session ran to the end; some records may still have failed (status PARTIAL). */
    suspend fun finishCompleted(id: Long, result: SyncResult, finishedAtEpochMs: Long) = dao.finishSession(
        id = id,
        finishedAtEpochMs = finishedAtEpochMs,
        status = if (result.failedCount > 0) SyncSessionStatus.PARTIAL else SyncSessionStatus.SUCCESS,
        pushedCount = result.pushedCount,
        pulledCount = result.pulledCount,
        failedCount = result.failedCount,
        errorMessage = null,
    )

    /** The session was aborted by an error. */
    suspend fun finishFailed(id: Long, errorMessage: String?, finishedAtEpochMs: Long) = dao.finishSession(
        id = id,
        finishedAtEpochMs = finishedAtEpochMs,
        status = SyncSessionStatus.FAILED,
        pushedCount = 0,
        pulledCount = 0,
        failedCount = 1,
        errorMessage = errorMessage,
    )

    suspend fun getLatestSuccessfulSession(): SyncSessionEntity? = dao.getLatestSuccessfulSession()
}
