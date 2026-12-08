package com.z23u184.studymate.data.network

import com.z23u184.studymate.domain.logging.StudyMateLogger
import okhttp3.Interceptor
import okhttp3.Response
import java.io.IOException
import kotlin.system.measureTimeMillis

private const val HTTP_CLIENT_ERROR = 400
private const val HTTP_SERVER_ERROR = 500

class NetworkLoggingInterceptor : Interceptor {
    override fun intercept(chain: Interceptor.Chain): Response {
        val request = chain.request()
        val method = request.method
        val path = request.url.encodedPath

        StudyMateLogger.i(TAG, "HTTP request started: method=$method path=$path")

        var response: Response? = null
        val elapsedMs = try {
            measureTimeMillis {
                response = chain.proceed(request)
            }
        } catch (error: IOException) {
            StudyMateLogger.e(TAG, "HTTP request failed: method=$method path=$path", error)
            throw error
        }

        val completedResponse = response ?: error("Response is missing")
        val status = completedResponse.code
        val message = "HTTP response received: method=$method path=$path status=$status durationMs=$elapsedMs"
        if (status >= HTTP_SERVER_ERROR) {
            StudyMateLogger.e(TAG, message)
        } else if (status >= HTTP_CLIENT_ERROR) {
            StudyMateLogger.w(TAG, message)
        } else {
            StudyMateLogger.i(TAG, message)
        }

        return completedResponse
    }

    private companion object {
        const val TAG = "Network"
    }
}
