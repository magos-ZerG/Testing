package com.z23u184.studymate.domain.validation

import com.z23u184.studymate.domain.DomainError
import com.z23u184.studymate.domain.DomainResult

private const val DEFAULT_MAX_SIZE_BYTES = 25L * 1024L * 1024L // 25 MiB per file (the server accepts up to 50 MiB)

class DefaultAttachmentValidator(
    private val maxSizeBytes: Long = DEFAULT_MAX_SIZE_BYTES,
    private val allowedMimeTypes: Set<String> = setOf(
        "image/jpeg",
        "image/png",
        "application/pdf",
        "text/plain"
    )
) : AttachmentValidator {

    override fun validate(
        fileName: String,
        mimeType: String,
        sizeBytes: Long
    ): DomainResult<Unit> {
        if (fileName.trim().isEmpty()) {
            return DomainResult.Failure(DomainError.EmptyAttachmentFileName)
        }

        if (sizeBytes < 0L) {
            return DomainResult.Failure(DomainError.InvalidAttachmentSize)
        }

        if (sizeBytes > maxSizeBytes) {
            return DomainResult.Failure(DomainError.AttachmentTooLarge)
        }

        if (mimeType !in allowedMimeTypes) {
            return DomainResult.Failure(DomainError.UnsupportedAttachmentType)
        }

        return DomainResult.Success(Unit)
    }
}
