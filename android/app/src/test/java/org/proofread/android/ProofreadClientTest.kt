package org.proofread.android

import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test
import org.proofread.android.core.CancelToken
import org.proofread.android.core.ErrorKind
import org.proofread.android.core.Health
import org.proofread.android.core.HealthStatus
import org.proofread.android.core.OpenAiHttpClient
import org.proofread.android.core.Phase
import org.proofread.android.core.Progress
import org.proofread.android.core.Prompts
import org.proofread.android.core.ProofreadException
import org.proofread.android.core.RequestCancelledException
import org.proofread.android.core.ServerConfig
import org.proofread.android.core.normalizeBaseUrl
import org.proofread.android.core.splitParagraphs
import org.proofread.android.core.warningText
import java.net.InetAddress
import java.net.ServerSocket
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

class ProofreadClientTest {
    private class Request(val path: String, val key: String?, val json: JSONObject) {
        val text: String get() = json.getJSONArray("messages").getJSONObject(1).getString("content")
    }

    private val requests = CopyOnWriteArrayList<Request>()
    private val gets = CopyOnWriteArrayList<String>()
    private var onPost: (Exchange, Request) -> Unit = { exchange, _ -> exchange.stream("Hallo", " Welt.") }
    private var onGet: (Exchange) -> Unit = { it.reply(404, "{}") }
    private val server = StubHttpServer { exchange ->
        if (exchange.method == "GET") {
            gets += exchange.path
            onGet(exchange)
        } else {
            val request = Request(exchange.path, exchange.headers["authorization"], JSONObject(exchange.body))
            requests += request
            onPost(exchange, request)
        }
    }

    @After
    fun stop() = server.close()

    private fun Exchange.stream(vararg pieces: String, finish: String? = "stop") {
        val events = mutableListOf("""{"choices":[{"delta":{}}],"prompt_progress":{"total":100,"processed":50}}""")
        pieces.mapTo(events) { piece ->
            val choice = JSONObject().put("delta", JSONObject().put("content", piece)).put("finish_reason", JSONObject.NULL)
            JSONObject().put("model", "gemma-4-e2b").put("choices", JSONArray().put(choice)).toString()
        }
        if (finish != null) events += """{"choices":[{"delta":{},"finish_reason":"$finish"}]}"""
        reply(200, events.joinToString("") { "data: $it\n\n" } + "data: [DONE]\n\n", "text/event-stream; charset=utf-8")
    }

    private fun config(apiKey: String = "", timeoutS: Int = 5, disableThinking: Boolean = true) =
        ServerConfig("http://127.0.0.1:${server.port}/v1", "gemma-4-e2b", apiKey, timeoutS, disableThinking)

    private fun client(config: ServerConfig = config()) =
        OpenAiHttpClient(config, startupWaitMs = 100, startupPollMs = 5)

    private fun check(text: String, config: ServerConfig = config()) = client(config).proofread(text, Prompts.DE_EN)

    private fun failure(text: String = "hallo welt", config: ServerConfig = config()): ProofreadException =
        assertThrows(ProofreadException::class.java) { check(text, config) }

    @Test
    fun streamsTheAnswerWithProgress() {
        val seen = mutableListOf<Progress>()
        val done = client(config("geheim")).proofread("hallo welt", Prompts.EN, onProgress = { seen += it })
        assertEquals("Hallo Welt.", done.text)
        assertEquals("gemma-4-e2b", done.model)
        assertEquals(Progress(Phase.READING, 0.5), seen.first())
        assertEquals(Progress(Phase.WRITING, 1.0), seen.last())

        val request = requests.single()
        assertEquals("/v1/chat/completions", request.path)
        assertEquals("Bearer geheim", request.key)
        assertEquals("hallo welt", request.text)
        assertEquals(Prompts.EN, request.json.getJSONArray("messages").getJSONObject(0).getString("content"))
        assertEquals(0.0, request.json.getDouble("temperature"), 0.0)
        assertEquals("none", request.json.getString("reasoning_effort"))
        assertFalse(request.json.getJSONObject("chat_template_kwargs").getBoolean("enable_thinking"))
    }

    @Test
    fun understandsServersWithoutStreaming() {
        onPost = { exchange, _ -> exchange.reply(200, """{"choices":[{"message":{"content":"Größe."}}]}""") }
        assertEquals("Größe.", check("groesse").text)
        assertNull(requests.single().key)
    }

    @Test
    fun asksAgainWithoutWhatTheServerRejects() {
        for (status in listOf(400, 422)) {
            for ((unknown, sent) in listOf("reasoning_effort" to 2, "chat_template_kwargs" to 3, "cache_prompt" to 3)) {
                requests.clear()
                onPost = { exchange, request ->
                    if (request.json.has(unknown)) exchange.reply(status, """{"error":"no"}""") else exchange.stream("Gut.")
                }
                assertEquals("Gut.", check("gut").text)
                assertEquals("$status $unknown", sent, requests.size)
            }
        }
    }

    @Test
    fun givesUpIfThePlainRequestIsRejectedToo() {
        onPost = { exchange, _ -> exchange.reply(400, """{"error":"no"}""") }
        assertEquals(ErrorKind.GENERIC, failure(config = config(disableThinking = false)).kind)
        assertEquals(2, requests.size)
        assertFalse(requests.any { it.json.has("reasoning_effort") })
        assertFalse(requests.last().json.has("cache_prompt"))
    }

    @Test
    fun rejectedParametersAreLearnedOnce() {
        onPost = { exchange, request ->
            if (request.json.has("reasoning_effort")) exchange.reply(400, "{}") else exchange.stream(request.text)
        }
        check("eins\n\nzwei\n\ndrei")
        assertEquals(listOf("eins", "eins", "zwei", "drei"), requests.map { it.text })
    }

    @Test
    fun errorsHaveTheirKind() {
        for ((status, body, kind) in listOf(
            Triple(401, "{}", ErrorKind.AUTH),
            Triple(404, """{"error":"model not found"}""", ErrorKind.MODEL_MISSING),
            Triple(400, """{"error":"exceeds the available context size"}""", ErrorKind.TOO_LONG),
            Triple(500, "{}", ErrorKind.GENERIC),
            Triple(503, """{"error":{"message":"Loading model"}}""", ErrorKind.STARTING),
            Triple(200, "<html>", ErrorKind.GENERIC),
        )) {
            onPost = { exchange, _ -> exchange.reply(status, body) }
            assertEquals("$status $body", kind, failure().kind)
        }
    }

    @Test
    fun wrongSettingsAreExplainedWithoutARequest() {
        assertEquals(ErrorKind.NOT_SET_UP, failure(config = config().copy(baseUrl = " ")).kind)
        assertEquals(ErrorKind.BAD_URL, failure(config = config().copy(baseUrl = "192.168.1.10:11434")).kind)
        assertEquals(ErrorKind.AUTH, failure(config = config(apiKey = "zwei wörter")).kind)
        assertEquals(0, requests.size)
        val closedPort = ServerSocket(0, 1, InetAddress.getLoopbackAddress()).use { it.localPort }
        assertEquals(ErrorKind.UNREACHABLE, failure(config = config().copy(baseUrl = "http://127.0.0.1:$closedPort")).kind)
    }

    @Test
    fun cutOffAnswersAreNeverUsed() {
        onPost = { exchange, _ -> exchange.stream("Hallo", finish = null) }
        assertEquals(ErrorKind.GENERIC, failure().kind)
        onPost = { exchange, _ -> exchange.stream("Hallo", finish = "length") }
        assertEquals(ErrorKind.TOO_LONG, failure().kind)
        onPost = { exchange, _ -> exchange.reply(200, "data: {\"error\":{\"message\":\"kaputt\"}}\n\n", "text/event-stream") }
        assertEquals("kaputt", failure().message)
    }

    @Test
    fun aConnectionThatDropsInTheMiddleIsAnError() {
        val event = "data: {\"choices\":[{\"delta\":{\"content\":\"Hallo\"}}]}\n\n"
        onPost = { exchange, _ ->
            exchange.start(200, listOf("Content-Type" to "text/event-stream", "Content-Length" to "9999"))
            exchange.send(event)
        }
        assertEquals(ErrorKind.GENERIC, failure().kind)
    }

    @Test
    fun waitsWhileTheModelLoads() {
        onPost = { exchange, _ ->
            if (requests.size < 3) exchange.reply(503, """{"error":"Loading model"}""") else exchange.stream("Gut.")
        }
        assertEquals("Gut.", check("gut").text)
    }

    @Test
    fun aSilentServerTimesOut() {
        val release = CountDownLatch(1)
        onPost = { _, _ -> release.await(10, TimeUnit.SECONDS) }
        assertEquals(ErrorKind.TIMEOUT, failure(config = config(timeoutS = 1)).kind)
        release.countDown()
    }

    @Test
    fun cancelReturnsAtOnce() {
        val received = CountDownLatch(1)
        val release = CountDownLatch(1)
        onPost = { _, _ ->
            received.countDown()
            release.await(10, TimeUnit.SECONDS)
        }
        val token = CancelToken()
        var error: Throwable? = null
        val asking = thread {
            error = runCatching { client(config(timeoutS = 30)).proofread("hallo", Prompts.DE, token) }.exceptionOrNull()
        }
        assertTrue(received.await(5, TimeUnit.SECONDS))
        token.cancel()
        asking.join(3_000)
        assertFalse("still waiting", asking.isAlive)
        assertTrue("$error", error is RequestCancelledException)
        release.countDown()

        requests.clear()
        assertThrows(RequestCancelledException::class.java) { client().proofread("hallo", Prompts.DE, token) }
        assertEquals(0, requests.size)
    }

    @Test
    fun cancelInTheMiddleOfAnAnswerIsNeverAPartialResult() {
        onPost = { exchange, request -> exchange.stream(request.text) }
        val token = CancelToken()
        assertThrows(RequestCancelledException::class.java) {
            client().proofread("eins\n\nzwei\n\ndrei", Prompts.DE, token) { if (requests.size == 2) token.cancel() }
        }
        assertEquals(2, requests.size)
    }

    @Test
    fun theKeyIsNotSentToARedirectTarget() {
        onPost = { exchange, _ ->
            exchange.reply(307, "", headers = arrayOf("Location" to "http://127.0.0.1:${server.port}/elsewhere"))
        }
        assertEquals(ErrorKind.GENERIC, failure(config = config("geheim")).kind)
        assertEquals(listOf("/v1/chat/completions"), requests.map { it.path })
    }

    @Test
    fun theKeyNeverAppearsInAnError() {
        // Not 401: the JDK hides the body of that, unlike Android.
        onPost = { exchange, _ -> exchange.reply(403, "wrong key geheim") }
        assertEquals("HTTP 403: wrong key …", failure(config = config("geheim")).message)
    }

    @Test
    fun splittingLosesNothing() {
        for ((text, paragraphs) in listOf(
            "eins" to listOf("eins"),
            "eins\nzwei" to listOf("eins\nzwei"),
            "eins\n\n\n  zwei \n \t\ndrei\n" to listOf("eins", "zwei", "drei"),
            "eins\r\n\r\nzwei" to listOf("eins", "zwei"),
            "so:\n```py\nx = 1\n\ny = 2\n```\nund dann" to listOf("so:", "und dann"),
            "~~~\na\n~~~\n\neins" to listOf("eins"),
            "- eins\n\n  ```\n  x\n\n  y\n  ```\n\n- zwei" to listOf("- eins", "- zwei"),
            "eins\n\n---\n\n42" to listOf("eins"),
            "```\nnie geschlossen\n\nzwei" to listOf("```\nnie geschlossen", "zwei"),
            "Hallo Anna,\n\nich komme.\n\nBis dann" to listOf("Hallo Anna,\n\nich komme.", "Bis dann"),
            "" to emptyList(),
        )) {
            val parts = splitParagraphs(text)
            assertEquals(text, parts.joinToString("") { it.text })
            assertEquals(paragraphs, parts.filter { it.isParagraph }.map { it.body })
        }
    }

    @Test
    fun theIndentationOfAListIsKeptAndNotSent() {
        onPost = { exchange, request -> exchange.stream(request.text.replace("fehlr", "Fehler")) }
        for ((text, sent) in listOf(
            "Liste:\n\n  - ein fehlr\n    - zwei\n \t\n  - ein fehlr\n  - drei\n\n\teins\n\tzwei\n" to
                listOf("Liste:", "- ein fehlr\n  - zwei", "- ein fehlr\n- drei", "eins\nzwei"),
            // A first line that is indented more than the others, and an empty line inside.
            "a\n\n    - eins,\n \n  - ein fehlr" to listOf("a", "- eins,\n \n- ein fehlr"),
        )) {
            requests.clear()
            assertEquals(text.replace("fehlr", "Fehler"), check(text).text)
            assertEquals(sent, requests.map { it.text })
        }
    }

    @Test
    fun codeAndEmptyLinesAreNeverSent() {
        onPost = { exchange, request -> exchange.stream(request.text.replace("fehlr", "Fehler")) }
        val text = "\n  ein fehlr\n\n\n```\nfehlr = 1\n\nfehlr\n```\nnoch ein fehlr \r\n\r\nende\n"
        assertEquals(text.replace("ein fehlr", "ein Fehler"), check(text).text)
        assertEquals(listOf("ein fehlr", "noch ein fehlr", "ende"), requests.map { it.text })
        requests.clear()
        assertEquals("```\nfehlr\n```", check("```\nfehlr\n```").text)
        assertEquals(0, requests.size)
    }

    @Test
    fun finishedParagraphsSurviveAFailureAndAreNotSentAgain() {
        var broken = true
        onPost = { exchange, request ->
            if (broken && request.text.startsWith("zwei")) {
                exchange.reply(500, "{}")
            } else {
                exchange.stream(request.text.replace("fehlr", "Fehler"))
            }
        }
        val client = client()
        val text = "ein fehlr\n\nzwei fehlr\n\ndrei"
        val partial = client.proofread(text, Prompts.DE)
        assertEquals("ein Fehler\n\nzwei fehlr\n\ndrei", partial.text)
        assertTrue(partial.warning, partial.warning.startsWith("Nicht alles geprüft: 2 von 3 Absätzen"))
        assertTrue(warningText(partial.warning, german = false).startsWith("Not everything was checked: 2 of 3"))

        broken = false
        requests.clear()
        val done = client.proofread(text, Prompts.DE)
        assertEquals("ein Fehler\n\nzwei Fehler\n\ndrei" to "", done.text to done.warning)
        assertEquals(listOf("zwei fehlr", "drei"), requests.map { it.text })
    }

    @Test
    fun progressCoversTheWholeText() {
        onPost = { exchange, request -> exchange.stream(request.text) }
        val seen = mutableListOf<Progress>()
        client().proofread("ein fehlr\n\nund noch zwei\n\nende", Prompts.DE, onProgress = { seen += it })
        val written = seen.filter { it.phase == Phase.WRITING }.map { it.fraction }
        assertEquals(written.sorted(), written)
        assertEquals(1.0, written.last(), 1e-9)
    }

    @Test
    fun healthOfLlamaServer() {
        var status = 200
        onGet = { exchange ->
            when (exchange.path) {
                "/health" -> exchange.reply(status, """{"status":"ok"}""")
                "/props" -> exchange.reply(if (exchange.headers["authorization"] == "Bearer k") 200 else 401, "{}")
                else -> exchange.reply(404, "{}")
            }
        }
        assertEquals(Health(HealthStatus.OK), client(config("k")).checkHealth())
        assertEquals(Health(HealthStatus.AUTH), client(config("falsch")).checkHealth())
        status = 503
        assertEquals(Health(HealthStatus.LOADING), client(config("k")).checkHealth())
        assertEquals(0, requests.size)
    }

    @Test
    fun healthOfOtherServers() {
        var models = """{"data":[{"id":"gemma-4-e2b:latest"}]}"""
        var status = 200
        onGet = { exchange ->
            if (exchange.path == "/v1/models") exchange.reply(status, models) else exchange.reply(404, "")
        }
        assertEquals(Health(HealthStatus.OK), client().checkHealth())
        assertEquals(listOf("/health", "/v1/models"), gets.toList())
        models = """{"data":[{"id":"llama3"}]}"""
        assertEquals(Health(HealthStatus.MODEL_NOT_LISTED, "llama3"), client().checkHealth())
        status = 403
        assertEquals(HealthStatus.AUTH, client().checkHealth().status)
        status = 500
        assertEquals(Health(HealthStatus.HTTP_ERROR, "HTTP 500"), client().checkHealth())
        assertEquals(HealthStatus.BAD_URL, client(config().copy(baseUrl = "nix")).checkHealth().status)
        server.close()
        assertEquals(HealthStatus.UNREACHABLE, client().checkHealth().status)
    }

    @Test
    fun addresses() {
        assertEquals("http://192.168.1.10:11434/v1", normalizeBaseUrl(" http://192.168.1.10:11434/ "))
        assertEquals("https://pc.tail1234.ts.net/v1", normalizeBaseUrl("https://pc.tail1234.ts.net/v1/"))
        assertEquals("https://example.org/api/openai", normalizeBaseUrl("https://example.org/api/openai"))
        for (bad in listOf("", "192.168.1.10:11434", "ftp://a/v1", "http://", "http://u:p@a/v1", "http://a b/v1")) {
            assertNull(bad, normalizeBaseUrl(bad))
        }
    }
}
