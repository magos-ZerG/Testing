package com.z23u184.studymate.app.ui.task.taskdetails

import android.content.Context
import android.content.Intent
import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.Stable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.platform.LocalContext
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.navigation.NavHostController
import com.z23u184.studymate.app.navigation.AppDestinations
import com.z23u184.studymate.app.navigation.popBackStackOrNavigate
import com.z23u184.studymate.app.ui.common.UiEvent
import com.z23u184.studymate.domain.model.TaskStatus
import kotlin.time.ExperimentalTime
import kotlin.time.Instant

/** Dialog state of the task details screen (shared by [TaskDetailsScreen] and [TaskDetailsTestScreen]). */
@Stable
@OptIn(ExperimentalTime::class)
internal class TaskDetailsDialogState(initialDeadlineAt: Instant?) {
    var attachmentPendingDelete by mutableStateOf<AttachmentUi?>(null)
    var isDeleteSolutionVisible by mutableStateOf(false)
    var isEditSolutionVisible by mutableStateOf(false)
    var solutionText by mutableStateOf("")
    var isEditTaskVisible by mutableStateOf(false)
    var taskTitle by mutableStateOf("")
    var taskDescription by mutableStateOf("")
    var taskStatus by mutableStateOf(TaskStatus.PLANNED)
    var taskDeadlineAt by mutableStateOf(initialDeadlineAt)

    fun openEditSolution(state: TaskDetailsScreenUiState) {
        solutionText = state.solutionText.orEmpty()
        isEditSolutionVisible = true
    }

    fun openDeleteSolution(state: TaskDetailsScreenUiState) {
        if (state.hasSolution) {
            isDeleteSolutionVisible = true
        }
    }

    fun openEditTask(state: TaskDetailsScreenUiState) {
        taskTitle = state.title
        taskDescription = state.description
        taskStatus = runCatching { state.status }.getOrDefault(TaskStatus.PLANNED)
        taskDeadlineAt = state.deadlineAt
        isEditTaskVisible = true
    }

    /** The dialog stays open while the value is blank: the view model reports the validation error. */
    fun confirmSolution(viewModel: TaskDetailsScreenViewModel) {
        if (solutionText.isNotBlank()) {
            isEditSolutionVisible = false
        }
        viewModel.onSaveSolutionClick(solutionText)
    }

    fun confirmTask(viewModel: TaskDetailsScreenViewModel) {
        if (taskTitle.isNotBlank()) {
            isEditTaskVisible = false
        }
        viewModel.onSaveTaskClick(
            titleValue = taskTitle,
            descriptionValue = taskDescription,
            status = taskStatus,
            deadlineAt = taskDeadlineAt,
        )
    }
}

@OptIn(ExperimentalTime::class)
@Composable
internal fun rememberTaskDetailsDialogState(initialDeadlineAt: Instant?): TaskDetailsDialogState =
    remember { TaskDetailsDialogState(initialDeadlineAt) }

/** Reloads the task on every resume and handles the view model's one-off events. */
@Composable
internal fun TaskDetailsEffects(
    viewModel: TaskDetailsScreenViewModel,
    navController: NavHostController,
    snackbarHostState: SnackbarHostState,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    DisposableEffect(lifecycleOwner) {
        val observer = LifecycleEventObserver { _, event ->
            if (event == Lifecycle.Event.ON_RESUME) {
                viewModel.load()
            }
        }
        lifecycleOwner.lifecycle.addObserver(observer)
        onDispose { lifecycleOwner.lifecycle.removeObserver(observer) }
    }
    LaunchedEffect(Unit) {
        viewModel.events.collect { event -> handleTaskDetailsEvent(event, context, navController, snackbarHostState) }
    }
}

private suspend fun handleTaskDetailsEvent(
    event: UiEvent,
    context: Context,
    navController: NavHostController,
    snackbarHostState: SnackbarHostState,
) {
    when (event) {
        is UiEvent.NavigateTo -> navController.navigate(event.route)
        UiEvent.NavigateBack -> navController.popBackStackOrNavigate(AppDestinations.TOPICS)
        is UiEvent.ShowSnackbar -> snackbarHostState.showSnackbar(event.message.asString())
        is UiEvent.OpenAttachment -> {
            val intent = Intent(Intent.ACTION_VIEW)
                .setDataAndType(event.uri, event.mimeType)
                .addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION)
            context.startActivity(intent)
        }
    }
}
