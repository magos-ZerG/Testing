package com.z23u184.studymate.data.sync.queue

import com.z23u184.studymate.data.db.entity.SyncOperation
import com.z23u184.studymate.data.db.entity.SyncQueueEntity

data class QueueMergeDecision(
    val keepExistingIds: List<Long>,
    val enqueueOperation: SyncOperation?,
    val dropIncoming: Boolean = false
)

/**
 * Collapses a new local mutation with the mutations of the same entity already waiting in the queue.
 * The decision depends on the latest queued operation and the incoming one (a 3 x 3 table).
 */
class QueueMutationMerger {
    fun merge(existing: List<SyncQueueEntity>, incomingOperation: SyncOperation): QueueMergeDecision {
        val latest = existing.maxByOrNull { it.createdAtEpochMs }
            ?: return QueueMergeDecision(emptyList(), incomingOperation)
        val ids = existing.map { it.id }
        return when (latest.operation) {
            SyncOperation.CREATE -> afterCreate(ids, incomingOperation)
            SyncOperation.UPDATE -> afterUpdate(ids, incomingOperation)
            SyncOperation.DELETE -> afterDelete(ids, incomingOperation)
        }
    }

    /** Not on the server yet: changes stay a CREATE; a delete cancels everything. */
    private fun afterCreate(ids: List<Long>, incoming: SyncOperation): QueueMergeDecision = when (incoming) {
        SyncOperation.CREATE, SyncOperation.UPDATE -> QueueMergeDecision(ids, SyncOperation.CREATE)
        SyncOperation.DELETE -> QueueMergeDecision(emptyList(), null)
    }

    private fun afterUpdate(ids: List<Long>, incoming: SyncOperation): QueueMergeDecision = when (incoming) {
        SyncOperation.CREATE, SyncOperation.UPDATE -> QueueMergeDecision(ids, SyncOperation.UPDATE)
        SyncOperation.DELETE -> QueueMergeDecision(ids, SyncOperation.DELETE)
    }

    /** A deleted entity ignores later updates; a re-create replaces the delete. */
    private fun afterDelete(ids: List<Long>, incoming: SyncOperation): QueueMergeDecision = when (incoming) {
        SyncOperation.CREATE -> QueueMergeDecision(ids, SyncOperation.CREATE)
        SyncOperation.UPDATE -> QueueMergeDecision(ids, SyncOperation.DELETE, dropIncoming = true)
        SyncOperation.DELETE -> QueueMergeDecision(ids, SyncOperation.DELETE)
    }
}
