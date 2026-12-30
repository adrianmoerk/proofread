package org.proofread.android.core

internal enum class Op { EQUAL, REPLACE, DELETE, INSERT }

internal data class Opcode(val op: Op, val i1: Int, val i2: Int, val j1: Int, val j2: Int)

/** Python's difflib.SequenceMatcher without junk, because the diff guard depends on how it aligns. */
internal class SequenceMatcher<T>(private val a: List<T>, private val b: List<T>) {
    private class Match(val i: Int, val j: Int, val size: Int)

    private val positionsInB: Map<T, List<Int>> = b.indices.groupBy { b[it] }

    private fun findLongestMatch(aLow: Int, aHigh: Int, bLow: Int, bHigh: Int): Match {
        var bestI = aLow
        var bestJ = bLow
        var bestSize = 0
        var lengths = HashMap<Int, Int>()
        for (i in aLow until aHigh) {
            val next = HashMap<Int, Int>()
            for (j in positionsInB[a[i]].orEmpty()) {
                if (j < bLow) continue
                if (j >= bHigh) break
                val size = (lengths[j - 1] ?: 0) + 1
                next[j] = size
                if (size > bestSize) {
                    bestI = i - size + 1
                    bestJ = j - size + 1
                    bestSize = size
                }
            }
            lengths = next
        }
        return Match(bestI, bestJ, bestSize)
    }

    private fun matchingBlocks(): List<Match> {
        val queue = ArrayDeque(listOf(intArrayOf(0, a.size, 0, b.size)))
        val found = mutableListOf<Match>()
        while (queue.isNotEmpty()) {
            val (aLow, aHigh, bLow, bHigh) = queue.removeLast()
            val match = findLongestMatch(aLow, aHigh, bLow, bHigh)
            if (match.size == 0) continue
            found += match
            if (aLow < match.i && bLow < match.j) queue += intArrayOf(aLow, match.i, bLow, match.j)
            val aNext = match.i + match.size
            val bNext = match.j + match.size
            if (aNext < aHigh && bNext < bHigh) queue += intArrayOf(aNext, aHigh, bNext, bHigh)
        }
        found.sortWith(compareBy({ it.i }, { it.j }))

        val merged = mutableListOf<Match>()
        for (match in found) {
            val last = merged.lastOrNull()
            if (last != null && last.i + last.size == match.i && last.j + last.size == match.j) {
                merged[merged.lastIndex] = Match(last.i, last.j, last.size + match.size)
            } else {
                merged += match
            }
        }
        merged += Match(a.size, b.size, 0)
        return merged
    }

    fun opcodes(): List<Opcode> {
        val result = mutableListOf<Opcode>()
        var i = 0
        var j = 0
        for (match in matchingBlocks()) {
            val op = when {
                i < match.i && j < match.j -> Op.REPLACE
                i < match.i -> Op.DELETE
                j < match.j -> Op.INSERT
                else -> null
            }
            if (op != null) result += Opcode(op, i, match.i, j, match.j)
            i = match.i + match.size
            j = match.j + match.size
            if (match.size > 0) result += Opcode(Op.EQUAL, match.i, i, match.j, j)
        }
        return result
    }
}
