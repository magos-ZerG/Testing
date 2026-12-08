package com.z23u184.studymate.app.mapper

import com.z23u184.studymate.app.ui.task.taskdetails.AttachmentUi
import com.z23u184.studymate.domain.model.Attachment

private const val BYTES_IN_KB = 1024

class SolutionUiMapper {
    fun mapAttachment(attachment: Attachment): AttachmentUi = AttachmentUi(
        id = attachment.id.value,
        remoteId = attachment.remoteId,
        fileName = attachment.fileName,
        mimeType = attachment.mimeType,
        sizeText = formatSize(attachment.sizeBytes),
        localPath = attachment.localPath,
    )

    private fun formatSize(sizeBytes: Long): String {
        if (sizeBytes < BYTES_IN_KB) return "$sizeBytes B"
        val kb = sizeBytes / BYTES_IN_KB.toDouble()
        if (kb < BYTES_IN_KB) return "%.1f KB".format(kb)
        val mb = kb / BYTES_IN_KB
        return "%.1f MB".format(mb)
    }
}
