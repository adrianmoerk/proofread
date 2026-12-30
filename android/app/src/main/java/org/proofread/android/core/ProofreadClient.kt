package org.proofread.android.core

import org.json.JSONArray
import org.json.JSONException
import org.json.JSONObject
import java.io.BufferedReader
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.Proxy
import java.net.SocketTimeoutException
import java.net.URI
import java.net.URISyntaxException
import java.net.URL
import java.util.concurrent.CountDownLatch
import java.util.concurrent.TimeUnit
import kotlin.concurrent.thread

/** Selects the wording of an error in the UI. */
enum class ErrorKind {
    NOT_SET_UP, BAD_URL, UNREACHABLE, AUTH, TIMEOUT, TOO_LONG, MODEL_MISSING, STARTING, GENERIC, CANCELLED,
}

open class ProofreadException(val kind: ErrorKind, message: String, cause: Throwable? = null) :
    Exception(message, cause)

/** The user cancelled; never shown as an error. */
class RequestCancelledException : ProofreadException(ErrorKind.CANCELLED, "Abgebrochen.")

enum class Phase { ASKING, STARTING, READING, WRITING }

data class Progress(val phase: Phase, val fraction: Double = 0.0)

data class Completion(
    val text: String,
    val model: String,
    /** Set when some paragraphs couldn't be checked; [text] has them unchanged. */
    val warning: String = "",
)

data class ServerConfig(
    val baseUrl: String,
    val model: String,
    val apiKey: String = "",
    /** How long the server may stay silent, not how long the whole answer may take. */
    val timeoutS: Int = DEFAULT_TIMEOUT_S,
    val disableThinking: Boolean = true,
) {
    companion object {
        const val DEFAULT_TIMEOUT_S = 45
    }
}

enum class HealthStatus { OK, MODEL_NOT_LISTED, LOADING, AUTH, HTTP_ERROR, UNREACHABLE, BAD_URL }

/** [detail] is a status code, a list of models or a technical message, depending on [status]. */
data class Health(val status: HealthStatus, val detail: String = "") {
    val isUsable: Boolean get() = status == HealthStatus.OK || status == HealthStatus.MODEL_NOT_LISTED
}

/** Lets another thread abort a running request by closing its connection. */
class CancelToken {
    private val latch = CountDownLatch(1)
    private var close: (() -> Unit)? = null

    val isCancelled: Boolean get() = latch.count == 0L

    fun throwIfCancelled() {
        if (isCancelled) throw RequestCancelledException()
    }

    /** Sleep, but wake up and throw on cancel. */
    fun sleep(millis: Long) {
        if (latch.await(millis, TimeUnit.MILLISECONDS)) throw RequestCancelledException()
    }

    internal fun attach(action: (() -> Unit)?) {
        synchronized(this) { close = action }
        if (action != null) throwIfCancelled()
    }

    fun cancel() {
        val action = synchronized(this) {
            latch.countDown()
            close.also { close = null }
        } ?: return
        // Closing a TLS connection writes to the network, which Android forbids on the main thread.
        thread(isDaemon = true, name = "proofread-cancel") { runCatching(action) }
    }
}

/** Whatever corrects a text. An on-device model could be another implementation. */
interface ProofreadBackend {
    /** Blocks until the answer is there. Throws [ProofreadException]. */
    fun proofread(
        text: String,
        systemPrompt: String,
        cancel: CancelToken = CancelToken(),
        onProgress: (Progress) -> Unit = {},
    ): Completion

    /** Blocks. Never throws. */
    fun checkHealth(): Health
}

/** The address in the form that the client uses, or null if it can't be one. */
fun normalizeBaseUrl(raw: String): String? {
    val url = raw.pyStrip().trimEnd('/')
    val uri = try {
        URI(url)
    } catch (_: URISyntaxException) {
        return null
    }
    val valid = uri.scheme?.lowercase() in setOf("http", "https") && !uri.host.isNullOrEmpty() &&
        uri.port != 0 && uri.port <= 65535 && uri.userInfo == null && uri.query == null && uri.fragment == null
    if (!valid) return null
    // Every server has its API under /v1, so an address without a path can only mean that.
    return if (uri.path.isNullOrEmpty()) "$url/v1" else url
}

/** Corrected paragraphs, so a second check only sends what changed. Kept in memory only. */
class ParagraphCache(private val size: Int = 256) {
    private val entries = object : LinkedHashMap<List<String>, Completion>(16, 0.75f, true) {
        override fun removeEldestEntry(eldest: MutableMap.MutableEntry<List<String>, Completion>): Boolean =
            this.size > this@ParagraphCache.size
    }

    @Synchronized
    fun get(key: List<String>): Completion? = entries[key]

    @Synchronized
    fun put(key: List<String>, value: Completion) {
        entries[key] = value
    }
}

/** A paragraph, or something between paragraphs that is never sent. */
internal class TextPart(val text: String, val isParagraph: Boolean) {
    var answer: Completion? = null

    /** The indentation that all lines share. Without it, "  - a\n  - b" is still a flat list. */
    private val margin: String = text.split("\n").filterNot { it.isPyBlank() }
        .map { line -> line.takeWhile { it == ' ' || it == '\t' } }
        .reduceOrNull { a, b -> a.commonPrefixWith(b) }.orEmpty()

    val body: String
        get() = text.split("\n").joinToString("\n") { if (it.isPyBlank()) it else it.removePrefix(margin) }.pyStrip()

    /** Models drop the space around a text, so it always comes from the original. */
    val result: String
        get() = answer?.let {
            text.takeWhile { c -> c.isPySpace() } + indented(it.text) + text.takeLastWhile { c -> c.isPySpace() }
        } ?: text

    /** The answer to [body] with the indentation of the original, except for the first line. */
    private fun indented(answer: String): String = answer.split("\n")
        .mapIndexed { index, line -> if (index == 0 || line.isPyBlank()) line else margin + line }
        .joinToString("\n")
}

// A line that opens or closes a code block.
private val FENCE = Regex("""^[ \t]*(`{3,}|~{3,})(.*)$""")

/**
 * Split into paragraphs, code blocks and empty lines. Joined, they are the text again.
 *
 * After a comma, as in "Hallo Anna,", the sentence goes on: alone, the next paragraph would
 * get a capital letter.
 */
internal fun splitParagraphs(text: String): List<TextPart> {
    val lines = mutableListOf<String>()
    var from = 0
    while (from < text.length) {
        val end = text.indexOf('\n', from).let { if (it < 0) text.length else it + 1 }
        lines += text.substring(from, end)
        from = end
    }

    fun content(line: String) = line.removeSuffix("\n").removeSuffix("\r")
    fun isEmptyLine(line: String) = content(line).all { it == ' ' || it == '\t' }

    /** Index after the closing line of the code block that starts here, or null. */
    fun codeBlockEnd(first: Int): Int? {
        val open = FENCE.find(content(lines[first])) ?: return null
        val (fence, info) = open.destructured
        if ('`' in info) return null
        for (i in first + 1 until lines.size) {
            val close = content(lines[i]).trimStart(' ', '\t')
            if (close.startsWith(fence) && close.trimEnd(' ', '\t').all { it == '`' || it == '~' }) return i + 1
        }
        return null
    }

    val parts = mutableListOf<TextPart>()
    val paragraph = StringBuilder()
    fun add(piece: String, isParagraph: Boolean) {
        // A line such as "---" has nothing to correct.
        if (piece.isNotEmpty()) parts += TextPart(piece, isParagraph && piece.any { it.isLetter() })
    }
    fun finishParagraph() {
        add(paragraph.toString(), true)
        paragraph.clear()
    }

    var i = 0
    while (i < lines.size) {
        val blockEnd = codeBlockEnd(i)
        if (blockEnd != null) {
            finishParagraph()
            add(lines.subList(i, blockEnd).joinToString(""), false)
            i = blockEnd
            continue
        }
        if (isEmptyLine(lines[i]) && !paragraph.trimEnd().endsWith(",")) {
            finishParagraph()
            add(lines[i], false)
        } else {
            paragraph.append(lines[i])
        }
        i++
    }
    finishParagraph()
    return parts
}

/** Asks any OpenAI-compatible server: llama-server, Ollama, LM Studio, vLLM and so on. */
class OpenAiHttpClient(
    private val config: ServerConfig,
    private val cache: ParagraphCache = ParagraphCache(),
    private val startupWaitMs: Long = 45_000,
    private val startupPollMs: Long = 500,
) : ProofreadBackend {
    private class ServerStartingException : Exception()

    private class ExtrasRejectedException(message: String) : ProofreadException(ErrorKind.GENERIC, message)

    /** How many versions of [payloads] this server has already rejected. */
    private var rejected = 0

    override fun proofread(
        text: String,
        systemPrompt: String,
        cancel: CancelToken,
        onProgress: (Progress) -> Unit,
    ): Completion {
        if (config.baseUrl.isBlank()) throw ProofreadException(ErrorKind.NOT_SET_UP, "")
        val baseUrl = normalizeBaseUrl(config.baseUrl)
            ?: throw ProofreadException(ErrorKind.BAD_URL, config.baseUrl)
        if (!isValidKey(config.apiKey)) throw ProofreadException(ErrorKind.AUTH, "")

        val parts = splitParagraphs(text)
        val paragraphs = parts.filter { it.isParagraph }
        if (paragraphs.isEmpty()) return Completion(text, config.model) // only code or numbers

        val total = paragraphs.sumOf { it.text.length }
        var before = 0
        var tooLong: ProofreadException? = null
        var failure: ProofreadException? = null
        for (part in paragraphs) {
            cancel.throwIfCancelled()
            val key = listOf(baseUrl, config.model, systemPrompt, part.body)
            part.answer = cache.get(key)
            if (part.answer == null) {
                try {
                    val answer = request(baseUrl, part.body, systemPrompt, cancel) { progress ->
                        // Once there is text, the bar must not go back to reading.
                        onProgress(
                            when {
                                progress.phase == Phase.WRITING ->
                                    Progress(Phase.WRITING, (before + progress.fraction * part.text.length) / total)
                                before > 0 && progress.phase == Phase.READING ->
                                    Progress(Phase.WRITING, before.toDouble() / total)
                                else -> progress
                            },
                        )
                    }
                    if (answer.text.isPyBlank()) throw ProofreadException(ErrorKind.GENERIC, "leere Antwort")
                    part.answer = answer.copy(text = sanitizeModelOutput(part.body, answer.text))
                        .also { cache.put(key, it) }
                } catch (e: RequestCancelledException) {
                    throw e
                } catch (e: ProofreadException) {
                    if (e.kind != ErrorKind.TOO_LONG) {
                        failure = e
                        break
                    }
                    tooLong = tooLong ?: e // shorter paragraphs still can fit
                }
            }
            before += part.text.length
            onProgress(Progress(Phase.WRITING, before.toDouble() / total))
        }

        val error = failure ?: tooLong
        val answers = paragraphs.mapNotNull { it.answer }
        if (error != null && answers.isEmpty()) throw error
        val warning = if (error == null) {
            ""
        } else {
            "Nicht alles geprüft: ${paragraphs.size - answers.size} von ${paragraphs.size} Absätzen " +
                "sind unverändert (${error.message.orEmpty().replace('\n', ' ')})"
        }
        return Completion(parts.joinToString("") { it.result }, answers.last().model, warning)
    }

    private fun request(
        baseUrl: String,
        text: String,
        systemPrompt: String,
        cancel: CancelToken,
        report: (Progress) -> Unit,
    ): Completion {
        val payloads = payloads(text, systemPrompt)
        val giveUp = System.nanoTime() + startupWaitMs * 1_000_000
        while (true) {
            cancel.throwIfCancelled()
            try {
                return requestOnce(baseUrl, text, payloads[rejected], rejected < payloads.lastIndex, cancel, report)
            } catch (_: ExtrasRejectedException) {
                rejected++
            } catch (_: ServerStartingException) {
                if (System.nanoTime() >= giveUp) throw ProofreadException(ErrorKind.STARTING, "HTTP 503")
                report(Progress(Phase.STARTING))
                cancel.sleep(startupPollMs)
            }
        }
    }

    /** The request in up to three versions, for servers that reject what they don't know. */
    private fun payloads(text: String, systemPrompt: String): List<JSONObject> {
        fun plain() = JSONObject()
            .put("model", config.model)
            .put("temperature", 0.0)
            .put("top_p", 1.0)
            .put("seed", 42)
            .put("stream", true)
            .put("max_tokens", ((text.length / 2.2).toInt() + 96).coerceIn(128, 4096))
            .put(
                "messages",
                JSONArray()
                    .put(JSONObject().put("role", "system").put("content", systemPrompt))
                    .put(JSONObject().put("role", "user").put("content", text)),
            )

        fun llama() = plain().put("return_progress", true).put("cache_prompt", true)
        if (!config.disableThinking) return listOf(llama(), plain())

        // Thinking costs seconds and can use up max_tokens. vLLM and llama-server know the
        // first switch, Ollama only the second one.
        fun quiet() = llama().put("chat_template_kwargs", JSONObject().put("enable_thinking", false))
        return listOf(quiet().put("reasoning_effort", "none"), quiet(), plain())
    }

    private fun requestOnce(
        baseUrl: String,
        text: String,
        payload: JSONObject,
        hasExtras: Boolean,
        cancel: CancelToken,
        report: (Progress) -> Unit,
    ): Completion {
        val connection = open("$baseUrl/chat/completions", config.timeoutS.coerceAtLeast(1) * 1000)
        var answering = false
        try {
            cancel.attach(connection::disconnect)
            val body = payload.toString().toByteArray()
            connection.requestMethod = "POST"
            connection.doOutput = true
            connection.setRequestProperty("Content-Type", "application/json")
            // Also keeps the connection from sending the text again by itself.
            connection.setFixedLengthStreamingMode(body.size)
            connect(connection)
            connection.outputStream.use { it.write(body) }

            val status = connection.responseCode
            if (status == HttpURLConnection.HTTP_OK) {
                answering = true
                return readAnswer(connection, text, cancel, report)
            }
            val detail = connection.errorStream?.use { readLimited(it) }.orEmpty()
            throw failureOf(status, detail, text, hasExtras)
        } catch (e: ProofreadException) {
            cancel.throwIfCancelled()
            throw e
        } catch (e: ServerStartingException) {
            throw e
        } catch (e: Exception) {
            cancel.throwIfCancelled()
            val kind = when {
                e is SocketTimeoutException -> ErrorKind.TIMEOUT
                e is IOException && !answering -> ErrorKind.UNREACHABLE
                else -> ErrorKind.GENERIC // a dropped connection or something that isn't JSON
            }
            throw ProofreadException(kind, withoutKey(e.message ?: e.javaClass.simpleName), e)
        } finally {
            cancel.attach(null)
            connection.disconnect()
        }
    }

    private fun failureOf(status: Int, detail: String, text: String, hasExtras: Boolean): Exception {
        if (status == 503 && "Loading model" in detail) return ServerStartingException()
        val message = "HTTP $status" + if (detail.isBlank()) "" else ": ${withoutKey(detail)}"
        if (status == 400 || status == 422) {
            // Some servers quote the request, and the user's text may contain these words.
            val quoted = JSONObject.quote(text).removeSurrounding("\"")
            val ownWords = if (text.length >= 12) detail.replace(quoted, "").replace(text, "") else detail
            if (CONTEXT_OVERFLOW.containsMatchIn(ownWords)) return ProofreadException(ErrorKind.TOO_LONG, message)
            if (hasExtras) return ExtrasRejectedException(message)
        }
        val kind = when {
            status == 401 || status == 403 -> ErrorKind.AUTH
            status == 404 && "model" in detail.lowercase() -> ErrorKind.MODEL_MISSING
            else -> ErrorKind.GENERIC
        }
        return ProofreadException(kind, message)
    }

    /** Collect a streamed answer, or a plain JSON one from servers without streaming. */
    private fun readAnswer(
        connection: HttpURLConnection,
        text: String,
        cancel: CancelToken,
        report: (Progress) -> Unit,
    ): Completion {
        var model = config.model
        val answer = StringBuilder()
        var finishReason = ""

        if ("text/event-stream" in connection.contentType.orEmpty().lowercase()) {
            val deadline = System.nanoTime() + MAX_ANSWER_NS
            connection.inputStream.bufferedReader().use { reader ->
                for (data in events(reader)) {
                    cancel.throwIfCancelled()
                    if (System.nanoTime() > deadline) throw SocketTimeoutException("Antwort dauert zu lange")
                    val chunk = JSONObject(data)
                    chunk.opt("error")?.takeIf { it != JSONObject.NULL }?.let { error ->
                        val message = (error as? JSONObject)?.optString("message") ?: error.toString()
                        throw ProofreadException(ErrorKind.GENERIC, withoutKey(message))
                    }
                    model = chunk.string("model") ?: model
                    val choices = chunk.optJSONArray("choices") ?: JSONArray()
                    for (i in 0 until choices.length()) {
                        val choice = choices.getJSONObject(i)
                        choice.optJSONObject("delta")?.string("content")?.let(answer::append)
                        finishReason = choice.string("finish_reason") ?: finishReason
                    }
                    val prompt = chunk.optJSONObject("prompt_progress")
                    val total = prompt?.optDouble("total", 0.0) ?: 0.0
                    if (answer.isNotEmpty()) {
                        report(Progress(Phase.WRITING, minOf(1.0, answer.length.toDouble() / maxOf(1, text.length))))
                    } else if (prompt != null && total > 0) {
                        report(Progress(Phase.READING, minOf(1.0, prompt.optDouble("processed", 0.0) / total)))
                    }
                }
            }
            cancel.throwIfCancelled()
            // A dropped connection must never pass as a corrected text.
            if (finishReason.isEmpty()) throw ProofreadException(ErrorKind.GENERIC, "Antwort unvollständig")
        } else {
            val data = JSONObject(connection.inputStream.use { readLimited(it) })
            cancel.throwIfCancelled()
            val choice = data.getJSONArray("choices").getJSONObject(0)
            answer.append(choice.getJSONObject("message").string("content") ?: throw JSONException("empty content"))
            finishReason = choice.string("finish_reason") ?: "stop"
            model = data.string("model") ?: model
        }
        if (finishReason == "length") {
            throw ProofreadException(ErrorKind.TOO_LONG, "Antwort wurde am Token-Limit abgeschnitten")
        }
        return Completion(answer.toString(), model)
    }

    override fun checkHealth(): Health {
        val baseUrl = normalizeBaseUrl(config.baseUrl) ?: return Health(HealthStatus.BAD_URL)
        if (!isValidKey(config.apiKey)) return Health(HealthStatus.AUTH)
        val root = baseUrl.removeSuffix("/v1")
        return try {
            val (status, body) = get("$root/health")
            if (status == 503) return Health(HealthStatus.LOADING)
            val state = parseObject(body)?.string("status")
            if (status == 200 && state != null) {
                when {
                    state !in setOf("ok", "ready", "no slot available") -> Health(HealthStatus.LOADING, state)
                    // llama-server answers /health and /models without a key, but not /props.
                    get("$root/props").first in setOf(401, 403) -> Health(HealthStatus.AUTH)
                    else -> Health(HealthStatus.OK)
                }
            } else {
                checkModels(baseUrl)
            }
        } catch (e: Exception) {
            Health(HealthStatus.UNREACHABLE, withoutKey(e.message ?: e.javaClass.simpleName))
        }
    }

    /** For servers without llama-server's /health, such as Ollama, LM Studio and vLLM. */
    private fun checkModels(baseUrl: String): Health {
        val (status, body) = get("$baseUrl/models")
        if (status == 401 || status == 403) return Health(HealthStatus.AUTH)
        if (status != 200) return Health(HealthStatus.HTTP_ERROR, "HTTP $status")
        val rows = parseObject(body)?.optJSONArray("data") ?: JSONArray()
        val models = (0 until rows.length()).mapNotNull { rows.optJSONObject(it)?.string("id") }
        if (models.isEmpty() || config.model in models || "${config.model}:latest" in models) {
            return Health(HealthStatus.OK)
        }
        val more = if (models.size > 5) " …" else ""
        return Health(HealthStatus.MODEL_NOT_LISTED, models.take(5).joinToString(", ") + more)
    }

    private fun get(url: String): Pair<Int, String> {
        val connection = open(url, HEALTH_TIMEOUT_MS)
        try {
            val status = connection.responseCode
            val stream = if (status < 400) connection.inputStream else connection.errorStream
            return status to stream?.use { readLimited(it) }.orEmpty()
        } finally {
            connection.disconnect()
        }
    }

    /** No proxy and no redirects, so the text and the key only ever reach the configured address. */
    private fun open(url: String, timeoutMs: Int): HttpURLConnection {
        val connection = URL(url).openConnection(Proxy.NO_PROXY) as HttpURLConnection
        connection.instanceFollowRedirects = false
        connection.useCaches = false
        connection.connectTimeout = minOf(timeoutMs, CONNECT_TIMEOUT_MS)
        connection.readTimeout = timeoutMs
        // Android asks for gzip by default, and that would hold back a streamed answer.
        connection.setRequestProperty("Accept-Encoding", "identity")
        if (config.apiKey.isNotBlank()) {
            connection.setRequestProperty("Authorization", "Bearer ${config.apiKey.pyStrip()}")
        }
        return connection
    }

    /** A server that can't be reached is something else than one that stopped answering. */
    private fun connect(connection: HttpURLConnection) {
        try {
            connection.connect()
        } catch (e: SocketTimeoutException) {
            throw ProofreadException(ErrorKind.UNREACHABLE, withoutKey(e.message.orEmpty()), e)
        }
    }

    /** Shorten foreign error text, and never repeat the key a server or library quotes. */
    private fun withoutKey(message: String): String {
        val key = config.apiKey.pyStrip()
        return (if (key.isEmpty()) message else message.replace(key, "…")).take(200)
    }

    private companion object {
        const val CONNECT_TIMEOUT_MS = 10_000
        const val HEALTH_TIMEOUT_MS = 5_000
        const val MAX_ANSWER_NS = 180_000_000_000L
        const val MAX_BODY_CHARS = 1_000_000

        val CONTEXT_OVERFLOW = Regex(
            """exceed_context_size|context[ _](?:size|length|window)|maximum context|""" +
                """(?:prompt|input) is too long|too many tokens""",
            RegexOption.IGNORE_CASE,
        )

        /** One printable ASCII word, or nothing; anything else can't be sent as a header. */
        fun isValidKey(key: String): Boolean = key.pyStrip().all { it in '!'..'~' }

        fun readLimited(stream: InputStream): String {
            val reader = stream.bufferedReader()
            val buffer = CharArray(8192)
            val text = StringBuilder()
            while (text.length < MAX_BODY_CHARS) {
                val count = reader.read(buffer)
                if (count < 0) break
                text.appendRange(buffer, 0, count)
            }
            return text.toString()
        }

        /** The data of each server-sent event, up to [DONE]. */
        fun events(reader: BufferedReader): Sequence<String> = reader.lineSequence()
            .filter { it.startsWith("data:") }
            .map { it.removePrefix("data:").trim() }
            .takeWhile { it != "[DONE]" }

        fun parseObject(body: String): JSONObject? = try {
            JSONObject(body)
        } catch (_: JSONException) {
            null
        }

        /** optString() would turn a JSON null into the word "null". */
        fun JSONObject.string(name: String): String? =
            if (isNull(name)) null else optString(name).takeIf { it.isNotEmpty() }
    }
}
