# R8 / ProGuard rules for proofread Android release builds.
# Keep Activities and ViewModels instantiated by Android / Jetpack.
-keep public class org.proofread.android.ui.MainActivity
-keep public class org.proofread.android.ui.ProcessTextActivity
-keep public class org.proofread.android.ui.ReviewViewModel { *; }
