package org.proofread.android

import java.io.InputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.SocketException
import kotlin.concurrent.thread

/** One request and the connection for its answer. Header names are in lower case. */
class Exchange(
    val method: String,
    val path: String,
    val headers: Map<String, String>,
    val body: String,
    private val socket: Socket,
) {
    fun reply(status: Int, body: String, type: String = "application/json", vararg headers: Pair<String, String>) {
        val bytes = body.toByteArray()
        start(status, listOf("Content-Type" to type, "Content-Length" to "${bytes.size}") + headers)
        socket.getOutputStream().write(bytes)
    }

    /** Status and headers. Without a length, the body ends when the connection does. */
    fun start(status: Int, headers: List<Pair<String, String>>) =
        send("HTTP/1.1 $status Stub\r\n${headers.joinToString("") { (k, v) -> "$k: $v\r\n" }}Connection: close\r\n\r\n")

    fun send(text: String) = socket.getOutputStream().run {
        write(text.toByteArray())
        flush()
    }
}

/**
 * A stand-in for a model server. The JDK has one in com.sun.net.httpserver, but unit tests
 * of an Android app are compiled without it.
 */
class StubHttpServer(private val handle: (Exchange) -> Unit) : AutoCloseable {
    private val listener = ServerSocket(0, 50, InetAddress.getByName("127.0.0.1"))
    val port: Int get() = listener.localPort

    init {
        thread(isDaemon = true) {
            try {
                while (true) {
                    val socket = listener.accept()
                    thread(isDaemon = true) { socket.use(::serve) }
                }
            } catch (_: SocketException) {
                // closed
            }
        }
    }

    private fun serve(socket: Socket) {
        try {
            val input = socket.getInputStream().buffered()
            val (method, path) = readLine(input).split(" ")
            val headers = generateSequence { readLine(input).ifEmpty { null } }
                .associate { it.substringBefore(":").lowercase() to it.substringAfter(":").trim() }
            val body = ByteArray(headers["content-length"]?.toInt() ?: 0)
            var read = 0
            while (read < body.size) read += input.read(body, read, body.size - read).also { check(it > 0) }
            handle(Exchange(method, path, headers, body.decodeToString(), socket))
        } catch (_: SocketException) {
            // the client is gone
        }
    }

    private fun readLine(input: InputStream): String {
        val line = StringBuilder()
        while (true) {
            val byte = input.read()
            if (byte < 0 || byte == '\n'.code) return line.toString().trimEnd('\r')
            line.append(byte.toChar())
        }
    }

    override fun close() = listener.close()
}
