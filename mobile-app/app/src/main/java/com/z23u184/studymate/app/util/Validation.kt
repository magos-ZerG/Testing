package com.z23u184.studymate.app.util

private const val MIN_EMAIL_LENGTH = 5 // shortest plausible address: a@b.c

fun isValidEmail(value: String): Boolean =
    value.contains('@') && value.contains('.') && value.length >= MIN_EMAIL_LENGTH
