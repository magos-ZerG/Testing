package com.z23u184.studymate.app.ui.task.tasklist.componentTest

import androidx.compose.runtime.Composable
import androidx.compose.ui.res.stringResource
import com.z23u184.studymate.app.R
import com.z23u184.studymate.app.ui.common.component.StudyMateTopBar
import com.z23u184.studymate.app.ui.task.tasklist.*
@Composable
fun TopicTaskListTopBar(topicTitle: String, onBackClick: () -> Unit) {
    StudyMateTopBar(title = topicTitle.ifBlank { stringResource(R.string.topic_questions) }, onBackClick = onBackClick)
}
