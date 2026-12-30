package org.proofread.android.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.Immutable
import androidx.compose.runtime.staticCompositionLocalOf
import androidx.compose.ui.graphics.Color

/** The colours of src/proofread/theme.py. Text is solid; highlights are translucent. */
@Immutable
data class Palette(
    /** Applied change. */
    val good: Color,
    /** Held back, please check. */
    val warn: Color,
    /** Removed text. */
    val bad: Color,
    val goodBg: Color,
    val warnBg: Color,
    val badBg: Color,
    val selectedBg: Color,
)

private val DarkPalette = Palette(
    good = Color(0xFF8FD9A3),
    warn = Color(0xFFF2C56B),
    bad = Color(0xFFFFA198),
    goodBg = Color(95, 200, 120).copy(alpha = 0.20f),
    warnBg = Color(240, 185, 75).copy(alpha = 0.18f),
    badBg = Color(235, 95, 95).copy(alpha = 0.20f),
    selectedBg = Color(90, 150, 255).copy(alpha = 0.36f),
)

private val LightPalette = Palette(
    good = Color(0xFF146C2E),
    warn = Color(0xFF7A4F00),
    bad = Color(0xFFA8201A),
    goodBg = Color(40, 160, 80).copy(alpha = 0.16f),
    warnBg = Color(230, 160, 20).copy(alpha = 0.20f),
    badBg = Color(220, 60, 50).copy(alpha = 0.13f),
    selectedBg = Color(40, 110, 240).copy(alpha = 0.22f),
)

private val DarkColors = darkColorScheme(
    primary = DarkPalette.good,
    onPrimary = Color(0xFF00391A),
    primaryContainer = Color(0xFF1F4D2D),
    onPrimaryContainer = Color(0xFFB8E6C4),
    secondary = Color(0xFFB7CCB9),
    onSecondary = Color(0xFF233426),
    secondaryContainer = Color(0xFF394B3C),
    onSecondaryContainer = Color(0xFFD3E8D4),
    error = DarkPalette.bad,
    onError = Color(0xFF5F1410),
    background = Color(0xFF111411),
    onBackground = Color(0xFFE1E3DE),
    surface = Color(0xFF111411),
    onSurface = Color(0xFFE1E3DE),
    surfaceVariant = Color(0xFF414941),
    onSurfaceVariant = Color(0xFFC1C9BF),
    surfaceContainerLowest = Color(0xFF0C0F0C),
    surfaceContainerLow = Color(0xFF191C19),
    surfaceContainer = Color(0xFF1D201D),
    surfaceContainerHigh = Color(0xFF282B27),
    surfaceContainerHighest = Color(0xFF323632),
    outline = Color(0xFF8B938A),
    outlineVariant = Color(0xFF414941),
)

private val LightColors = lightColorScheme(
    primary = LightPalette.good,
    onPrimary = Color.White,
    primaryContainer = Color(0xFFB8E6C4),
    onPrimaryContainer = Color(0xFF00210C),
    secondary = Color(0xFF506352),
    onSecondary = Color.White,
    secondaryContainer = Color(0xFFD3E8D4),
    onSecondaryContainer = Color(0xFF0E1F12),
    error = LightPalette.bad,
    onError = Color.White,
    background = Color(0xFFF8FAF4),
    onBackground = Color(0xFF191C19),
    surface = Color(0xFFF8FAF4),
    onSurface = Color(0xFF191C19),
    surfaceVariant = Color(0xFFDDE5DA),
    onSurfaceVariant = Color(0xFF414941),
    surfaceContainerLowest = Color.White,
    surfaceContainerLow = Color(0xFFF2F4EE),
    surfaceContainer = Color(0xFFECEFE8),
    surfaceContainerHigh = Color(0xFFE6E9E3),
    surfaceContainerHighest = Color(0xFFE1E3DE),
    outline = Color(0xFF717970),
    outlineVariant = Color(0xFFC1C9BF),
)

private val LocalPalette = staticCompositionLocalOf { LightPalette }

val palette: Palette
    @Composable get() = LocalPalette.current

@Composable
fun ProofreadTheme(dark: Boolean = isSystemInDarkTheme(), content: @Composable () -> Unit) {
    CompositionLocalProvider(LocalPalette provides if (dark) DarkPalette else LightPalette) {
        MaterialTheme(colorScheme = if (dark) DarkColors else LightColors, content = content)
    }
}
