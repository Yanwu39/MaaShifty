package com.aliothmoon.maafw.ui.tasks

import android.graphics.ImageDecoder
import android.graphics.drawable.Animatable2
import android.graphics.drawable.AnimatedImageDrawable
import android.graphics.drawable.Drawable
import android.widget.ImageView
import androidx.annotation.RawRes
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.viewinterop.AndroidView
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.compose.LocalLifecycleOwner
import androidx.lifecycle.compose.currentStateAsState
import com.aliothmoon.maafw.R
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext
import timber.log.Timber

private enum class MascotPhase(
    @param:RawRes val resId: Int,
    val looping: Boolean,
    /** 单次过渡的安全兜底超时（实测时长 + 余量），防止未绘制时永不回调卡死 */
    val fallbackTimeoutMs: Long = 0L,
) {
    IDLE(R.raw.shifty_idle, looping = true),
    WAKING(R.raw.shifty_wake, looping = false, fallbackTimeoutMs = 5_400L),
    WORKING(R.raw.shifty_working, looping = true),
    SLEEPING(R.raw.shifty_sleep, looping = false, fallbackTimeoutMs = 4_800L),
}

/**
 * 竖屏预览右侧的 4 态透明动图谢芙蒂（Android 9+ 原生 ImageDecoder / AnimatedImageDrawable，零第三方依赖）：
 * - 待机循环（打盹）→ 开跑触发苏醒站起（播 1 次）→ 工作循环（敲平板）→ 停止/结束触发坐下休息（播 1 次）→ 待机循环
 * - 切离任务页、全屏预览、进画中画或应用退后台时自动停播省电，且未播完的过渡态直接收束到稳态
 */
@Composable
internal fun ShiftyMascotView(
    running: Boolean,
    active: Boolean,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    val lifecycleState by LocalLifecycleOwner.current.lifecycle.currentStateAsState()
    val shouldPlay = active && lifecycleState.isAtLeast(Lifecycle.State.STARTED)

    var phase by remember { mutableStateOf(if (running) MascotPhase.WORKING else MascotPhase.IDLE) }
    var lastRunning by remember { mutableStateOf(running) }
    // 只有真正访问过任务页才启动 4 段解码，避免启动首页预组合时白解码 ~4.7MB 素材
    var hasEverBeenActive by remember { mutableStateOf(active) }
    if (active && !hasEverBeenActive) hasEverBeenActive = true

    // 仅在真实运行态翻转时切入单次过渡动画；首次组合已在运行则直接落 WORKING
    LaunchedEffect(running) {
        if (running != lastRunning) {
            lastRunning = running
            phase = if (running) {
                if (shouldPlay) MascotPhase.WAKING else MascotPhase.WORKING
            } else {
                if (shouldPlay) MascotPhase.SLEEPING else MascotPhase.IDLE
            }
        }
    }

    // 切离页面、进全屏/画中画或退后台时，若正处于单次过渡态则收束至目标稳态
    LaunchedEffect(shouldPlay) {
        if (!shouldPlay) {
            if (phase == MascotPhase.WAKING) phase = MascotPhase.WORKING
            if (phase == MascotPhase.SLEEPING) phase = MascotPhase.IDLE
        }
    }

    // 单次过渡超时兜底：若视图因遮挡未触发 draw() 导致 onAnimationEnd 未回调，仍能自动收束
    LaunchedEffect(phase, shouldPlay) {
        if (shouldPlay && !phase.looping && phase.fallbackTimeoutMs > 0L) {
            val expected = phase
            delay(expected.fallbackTimeoutMs)
            if (phase == expected) {
                phase = if (expected == MascotPhase.WAKING) MascotPhase.WORKING else MascotPhase.IDLE
            }
        }
    }

    // 后台线程按需预解 4 份 AnimatedImageDrawable（非动态图不入表，防止静态素材卡死过渡态）
    val drawables = remember { mutableStateMapOf<MascotPhase, AnimatedImageDrawable>() }
    LaunchedEffect(context, hasEverBeenActive) {
        if (!hasEverBeenActive) return@LaunchedEffect
        val initial = phase
        val order = listOf(initial) + MascotPhase.entries.filter { it != initial }
        for (item in order) {
            if (drawables.containsKey(item)) continue
            val decoded = withContext(Dispatchers.IO) {
                runCatching {
                    val source = ImageDecoder.createSource(context.resources, item.resId)
                    ImageDecoder.decodeDrawable(source)
                }.onFailure {
                    Timber.w(it, "Failed to decode mascot animation %s", item.name)
                }.getOrNull()
            }
            if (decoded is AnimatedImageDrawable) {
                decoded.repeatCount = if (item.looping) AnimatedImageDrawable.REPEAT_INFINITE else 0
                drawables[item] = decoded
            } else if (decoded != null) {
                Timber.w("Mascot resource %s is not animated, skipping", item.name)
            }
        }
    }

    // 离开组合时先清回调再停止所有动画，防止泄漏与幽灵回调
    DisposableEffect(Unit) {
        onDispose {
            drawables.values.forEach { anim ->
                anim.clearAnimationCallbacks()
                anim.stop()
            }
        }
    }

    // 目标态与回退态严格分离：只有 drawables[phase] 真正就绪时才按 phase 的单次/循环语义驱动
    val targetAnim = drawables[phase]
    val displayAnim = targetAnim ?: drawables[if (running) MascotPhase.WORKING else MascotPhase.IDLE]

    // 管理当前动画的启停与单次过渡结束回调
    DisposableEffect(targetAnim, displayAnim, phase, shouldPlay) {
        var callback: Animatable2.AnimationCallback? = null

        // 停掉非当前展示态的其余动画（先 clear 再 stop，避免 AOSP stop() 投递幽灵 onAnimationEnd）
        drawables.values.forEach { anim ->
            if (anim !== displayAnim && anim.isRunning) {
                anim.clearAnimationCallbacks()
                anim.stop()
            }
        }

        if (targetAnim != null) {
            targetAnim.clearAnimationCallbacks()
            if (shouldPlay) {
                if (!phase.looping) {
                    // 必须先 stop() 再 registerAnimationCallback：
                    // AOSP AnimatedImageDrawable.stop() 在运行中会 postOnAnimationEnd()，
                    // 先清回调 + stop() 后 mAnimationCallbacks 为 null，不会误杀新回调
                    targetAnim.stop()
                    val expectedPhase = phase
                    val cb = object : Animatable2.AnimationCallback() {
                        override fun onAnimationEnd(drawable: Drawable?) {
                            if (phase == expectedPhase) {
                                phase = when (expectedPhase) {
                                    MascotPhase.WAKING -> MascotPhase.WORKING
                                    MascotPhase.SLEEPING -> MascotPhase.IDLE
                                    else -> phase
                                }
                            }
                        }
                    }
                    callback = cb
                    targetAnim.registerAnimationCallback(cb)
                    targetAnim.start()
                } else if (!targetAnim.isRunning) {
                    targetAnim.start()
                }
            } else if (targetAnim.isRunning) {
                targetAnim.stop()
            }
        } else if (displayAnim != null) {
            // 目标态尚未解码完成：仅按稳态循环播/停回退图，绝不给回退图挂单次结束回调
            displayAnim.clearAnimationCallbacks()
            if (shouldPlay) {
                if (!displayAnim.isRunning) displayAnim.start()
            } else if (displayAnim.isRunning) {
                displayAnim.stop()
            }
        }

        onDispose {
            if (targetAnim != null && callback != null) {
                targetAnim.unregisterAnimationCallback(callback)
            }
        }
    }

    AndroidView(
        modifier = modifier,
        factory = { ctx ->
            ImageView(ctx).apply {
                scaleType = ImageView.ScaleType.FIT_CENTER
                adjustViewBounds = false
            }
        },
        update = { imageView ->
            if (imageView.drawable !== displayAnim) {
                imageView.setImageDrawable(displayAnim)
            }
        },
    )
}
