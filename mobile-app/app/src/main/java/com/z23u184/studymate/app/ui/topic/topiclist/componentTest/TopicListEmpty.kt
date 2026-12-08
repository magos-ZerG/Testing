package com.z23u184.studymate.app.ui.topic.topiclist.componentTest

import androidx.compose.runtime.Composable
import androidx.compose.ui.res.stringResource
import com.z23u184.studymate.app.R
import com.z23u184.studymate.app.ui.common.component.EmptyContent
import com.z23u184.studymate.app.ui.topic.topiclist.*
@Composable
fun TopicListEmpty() = EmptyContent(stringResource(R.string.no_topics))
