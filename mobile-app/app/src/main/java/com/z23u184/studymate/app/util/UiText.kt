package com.z23u184.studymate.app.util

import android.content.Context
import androidx.annotation.StringRes

sealed class UiText {
    data class DynamicString(val value: String) : UiText()
    data class StringResource(
        @StringRes val resId: Int,
        val args: List<Any> = emptyList(),
    ) : UiText()

    // Android's getString(id, vararg formatArgs) API needs the array spread; the args lists are tiny.
    @Suppress("SpreadOperator")
    fun asString(): String = when (this) {
        is DynamicString -> value
        is StringResource -> UiTextStringProvider.context?.getString(resId, *args.toTypedArray()).orEmpty()
    }

    @Suppress("SpreadOperator")
    fun asString(context: Context): String = when (this) {
        is DynamicString -> value
        is StringResource -> context.getString(resId, *args.toTypedArray())
    }
}

object UiTextStringProvider {
    var context: Context? = null
}

/** The server / exception message when there is one, otherwise the given localized fallback. */
fun Throwable.toUiText(@StringRes fallback: Int): UiText =
    message?.let(UiText::DynamicString) ?: UiText.StringResource(fallback)
