package com.z23u184.studymate.app.ui.task.taskdetails

import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.SnackbarHostState
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.navigation.NavHostController
import com.z23u184.studymate.app.R
import com.z23u184.studymate.app.ui.common.component.ConfirmDialog
import com.z23u184.studymate.app.ui.common.component.ErrorContent
import com.z23u184.studymate.app.ui.common.component.LoadingContent
import com.z23u184.studymate.app.ui.common.component.StudyMateScaffold
import com.z23u184.studymate.app.ui.task.taskdetails.component.*
import org.koin.androidx.compose.koinViewModel

@Composable
fun TaskDetailsScreen(
    navController: NavHostController,
    snackbarHostState: SnackbarHostState,
    viewModel: TaskDetailsScreenViewModel = koinViewModel(),
) {
    val state = viewModel.uiState.collectAsStateWithLifecycle().value
    val dialogs = rememberTaskDetailsDialogState(state.deadlineAt)
    // Pickers live as long as the screen: a reload (ON_RESUME after picking) must not drop the result.
    val descriptionAttachmentPicker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        uri?.let(viewModel::onAddDescriptionAttachment)
    }
    val solutionAttachmentPicker = rememberLauncherForActivityResult(ActivityResultContracts.GetContent()) { uri ->
        uri?.let(viewModel::onAddSolutionAttachment)
    }

    TaskDetailsEffects(viewModel, navController, snackbarHostState)
    TaskDetailsScreenDialogs(dialogs, viewModel)

    StudyMateScaffold(
        snackbarHostState = snackbarHostState,
        title = stringResource(R.string.view_task_title),
        onBackClick = viewModel::onBackClick,
    ) { padding ->
        when {
            state.isLoading -> LoadingContent()
            state.errorMessage != null -> ErrorContent(state.errorMessage.asString(), viewModel::load)
            else -> TaskDetailsScreenContent(
                state = state,
                dialogs = dialogs,
                viewModel = viewModel,
                padding = padding,
                onPickDescriptionAttachment = { descriptionAttachmentPicker.launch("*/*") },
                onPickSolutionAttachment = { solutionAttachmentPicker.launch("*/*") },
            )
        }
    }
}

@Composable
private fun TaskDetailsScreenContent(
    state: TaskDetailsScreenUiState,
    dialogs: TaskDetailsDialogState,
    viewModel: TaskDetailsScreenViewModel,
    padding: PaddingValues,
    onPickDescriptionAttachment: () -> Unit,
    onPickSolutionAttachment: () -> Unit,
) {
    Column(
        modifier = Modifier
            .fillMaxSize()
            .padding(padding)
            .padding(16.dp)
            .verticalScroll(rememberScrollState()),
        verticalArrangement = Arrangement.spacedBy(16.dp),
    ) {
        TaskDetailsHeader(
            title = state.title,
            status = state.status,
            deadlineAt = state.deadlineAt,
        )
        TaskDescriptionBlock(
            description = state.description,
            attachments = state.descriptionAttachments,
            onAddAttachmentClick = onPickDescriptionAttachment,
            onAttachmentClick = viewModel::onAttachmentClick,
            onDeleteAttachmentClick = { dialogs.attachmentPendingDelete = it },
        )
        TaskSolutionBlock(
            solutionText = state.solutionText,
            attachments = state.solutionAttachments,
            hasSolution = state.hasSolution,
            onAddAttachmentClick = onPickSolutionAttachment,
            onAttachmentClick = viewModel::onAttachmentClick,
            onDeleteAttachmentClick = { dialogs.attachmentPendingDelete = it },
        )
        TaskDetailsActions(
            hasSolution = state.hasSolution,
            onEditSolutionClick = { dialogs.openEditSolution(state) },
            onDeleteSolutionClick = { dialogs.openDeleteSolution(state) },
            onEditTaskClick = { dialogs.openEditTask(state) },
        )
    }
}

@Composable
private fun TaskDetailsScreenDialogs(dialogs: TaskDetailsDialogState, viewModel: TaskDetailsScreenViewModel) {
    dialogs.attachmentPendingDelete?.let { attachment ->
        ConfirmDialog(
            title = stringResource(R.string.delete_file_question),
            text = stringResource(R.string.delete_file_text, attachment.fileName),
            onConfirm = {
                dialogs.attachmentPendingDelete = null
                viewModel.onConfirmDeleteAttachment(attachment)
            },
            onDismiss = { dialogs.attachmentPendingDelete = null },
        )
    }
    if (dialogs.isDeleteSolutionVisible) {
        ConfirmDialog(
            title = stringResource(R.string.delete_solution_question),
            text = stringResource(R.string.delete_solution_text),
            onConfirm = {
                dialogs.isDeleteSolutionVisible = false
                viewModel.onConfirmDeleteSolution()
            },
            onDismiss = { dialogs.isDeleteSolutionVisible = false },
        )
    }
    if (dialogs.isEditSolutionVisible) {
        EditSolutionDialog(
            value = dialogs.solutionText,
            onValueChange = { dialogs.solutionText = it },
            onConfirm = { dialogs.confirmSolution(viewModel) },
            onDismiss = { dialogs.isEditSolutionVisible = false },
        )
    }
    if (dialogs.isEditTaskVisible) {
        EditTaskDialog(
            title = dialogs.taskTitle,
            description = dialogs.taskDescription,
            status = dialogs.taskStatus,
            deadlineAt = dialogs.taskDeadlineAt,
            onTitleChange = { dialogs.taskTitle = it },
            onDescriptionChange = { dialogs.taskDescription = it },
            onStatusChange = { dialogs.taskStatus = it },
            onDeadlineChange = { dialogs.taskDeadlineAt = it },
            onConfirm = { dialogs.confirmTask(viewModel) },
            onDismiss = { dialogs.isEditTaskVisible = false },
        )
    }
}
