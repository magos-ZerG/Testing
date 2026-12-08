package com.z23u184.studymate.data.network

import com.z23u184.studymate.data.network.api.StudyMateAuthApi
import com.z23u184.studymate.data.network.dto.RefreshRequestDto
import com.z23u184.studymate.data.network.dto.TokenPairResponseDto
import com.z23u184.studymate.data.session.AuthTokenLocalDataSource
import com.z23u184.studymate.domain.logging.StudyMateLogger
import kotlinx.coroutines.runBlocking
import okhttp3.Authenticator
import okhttp3.Request
import okhttp3.Response
import okhttp3.Route

class TokenRefreshAuthenticator(
    private val authTokenLocalDataSource: AuthTokenLocalDataSource,
    private val authApi: StudyMateAuthApi,
) : Authenticator {

    override fun authenticate(route: Route?, response: Response): Request? {
        if (responseCount(response) >= MAX_ATTEMPTS) {
            StudyMateLogger.w(
                TAG,
                "Token refresh stopped: repeated unauthorized response path=${response.request.url.encodedPath}"
            )
            return null
        }

        val requestToken = response.request.header("Authorization")
            ?.removePrefix("Bearer ")
            ?.trim()

        return synchronized(this) {
            val latestAccessToken = runBlocking { authTokenLocalDataSource.getAccessToken() }
            if (!latestAccessToken.isNullOrBlank() && latestAccessToken != requestToken) {
                // Another request has already refreshed the token while this one was waiting.
                StudyMateLogger.i(
                    TAG,
                    "Retrying request with already refreshed token path=${response.request.url.encodedPath}"
                )
                response.request.withAccessToken(latestAccessToken)
            } else {
                refreshTokens()?.let { response.request.withAccessToken(it.accessToken) }
            }
        }
    }

    /** Exchanges the refresh token for a new pair; null (and local tokens cleared on failure) if impossible. */
    private fun refreshTokens(): TokenPairResponseDto? {
        val refreshToken = runBlocking { authTokenLocalDataSource.getRefreshToken() } ?: run {
            StudyMateLogger.w(TAG, "Token refresh skipped: refresh token is missing")
            return null
        }

        StudyMateLogger.i(TAG, "Refreshing access token")
        val newTokens = runCatching {
            runBlocking {
                authApi.refresh(RefreshRequestDto(refreshToken))
            }
        }.onFailure { error ->
            StudyMateLogger.e(TAG, "Token refresh failed; clearing local tokens", error)
        }.getOrNull() ?: run {
            runBlocking { authTokenLocalDataSource.clearTokens() }
            return null
        }

        runBlocking {
            authTokenLocalDataSource.setAccessToken(newTokens.accessToken)
            authTokenLocalDataSource.setRefreshToken(newTokens.refreshToken)
        }
        StudyMateLogger.i(TAG, "Access token refreshed successfully")
        return newTokens
    }

    private fun Request.withAccessToken(token: String): Request = newBuilder()
        .header("Authorization", "Bearer $token")
        .build()

    private fun responseCount(response: Response): Int {
        var result = 1
        var current = response.priorResponse
        while (current != null) {
            result++
            current = current.priorResponse
        }
        return result
    }

    private companion object {
        const val TAG = "TokenRefreshAuthenticator"
        const val MAX_ATTEMPTS = 2 // the original request + one retry with a refreshed token
    }
}
