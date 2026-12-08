package com.z23u184.studymate.domain

/**
 * Domain errors, grouped by the entity they belong to. The groups let a `when` over them stay
 * exhaustive (checked by the compiler) while each branch handles a small set of cases.
 */
sealed interface DomainError {
    sealed interface TopicError : DomainError
    sealed interface TaskError : DomainError
    sealed interface AttachmentError : DomainError

    data object EmptyTopicTitle : TopicError
    data object TopicTitleTooLong : TopicError
    data object TopicTitleAlreadyExists : TopicError
    data object TopicNotFound : TopicError
    data object TopicHasTasks : TopicError

    data object EmptyTaskTitle : TaskError
    data object TaskTitleTooLong : TaskError
    data object TaskDescriptionTooLong : TaskError
    data object TaskNotFound : TaskError
    data object InvalidStatusTransition : TaskError

    data object SolutionNotFound : DomainError

    data object EmptyAttachmentFileName : AttachmentError
    data object InvalidAttachmentSize : AttachmentError
    data object AttachmentTooLarge : AttachmentError
    data object UnsupportedAttachmentType : AttachmentError
    data object AttachmentOwnerNotFound : AttachmentError
    data object AttachmentNotFound : AttachmentError
}
