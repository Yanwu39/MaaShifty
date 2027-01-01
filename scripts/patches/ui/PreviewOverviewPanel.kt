package com.aliothmoon.maafw.ui.tasks

import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Icon
import androidx.compose.material3.LinearProgressIndicator
import androidx.compose.material3.LocalMinimumInteractiveComponentSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.res.pluralStringResource
import androidx.compose.ui.res.stringResource
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.aliothmoon.maafw.R
import com.aliothmoon.maafw.i18n.asString
import com.aliothmoon.maafw.runner.ExecutionResult
import com.aliothmoon.maafw.runner.RunnerPhase
import com.aliothmoon.maafw.runner.isBusy
import com.aliothmoon.maafw.session.SessionUiState
import com.aliothmoon.maafw.theme.MaaDesignTokens
import com.aliothmoon.maafw.theme.MaaIcons
import com.aliothmoon.maafw.theme.MaaTheme
import com.aliothmoon.maafw.ui.components.MaaCardSurface
import com.aliothmoon.maafw.ui.components.MaaOutlinedButton

/**
 * 竖屏预览右侧栏（变体 2A：去大白框 + 轻状态小卡 + 居中 4 态透明谢芙蒂 + 并排双按钮）：
 * - 不再撑满全高画大白框，露出页面背景色保持呼吸感
 * - 顶部轻状态小卡给正文区固定最小高，避免待机/运行切换时挤压下方角色区导致跳动
 * - 中间居中呈现 4 态透明动图谢芙蒂，底栏按文案宽配比并排「放大/紧凑」「全屏」
 */
@Composable
internal fun PreviewOverviewPanel(
    state: SessionUiState,
    expanded: Boolean,
    mascotActive: Boolean,
    canEnterFullscreen: Boolean,
    onToggleExpanded: () -> Unit,
    onEnterFullscreen: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val running = state.runner.phase.isBusy
    val status = resolvePreviewBadgeStatus(state.watchdogState, running)

    Column(
        modifier = modifier,
        verticalArrangement = Arrangement.spacedBy(MaaDesignTokens.Spacing.sm),
    ) {
        // 顶部：固定最小高度的轻状态小卡，防止状态切换导致下方谢芙蒂尺寸跳动
        MaaCardSurface(modifier = Modifier.fillMaxWidth()) {
            Column(
                modifier = Modifier
                    .fillMaxWidth()
                    .padding(horizontal = MaaDesignTokens.Spacing.md, vertical = MaaDesignTokens.Spacing.sm),
                verticalArrangement = Arrangement.spacedBy(MaaDesignTokens.Spacing.xs),
            ) {
                Row(
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(MaaDesignTokens.Spacing.xs),
                ) {
                    Box(
                        modifier = Modifier
                            .size(MaaDesignTokens.IconSize.dotMd)
                            .clip(CircleShape)
                            .background(previewBadgeColor(status)),
                    )
                    Text(
                        text = previewBadgeLabel(status),
                        style = MaterialTheme.typography.titleSmall,
                        fontWeight = FontWeight.SemiBold,
                        color = MaterialTheme.colorScheme.onSurface,
                        maxLines = 1,
                        overflow = TextOverflow.Ellipsis,
                    )
                }
                Box(
                    modifier = Modifier
                        .fillMaxWidth()
                        .heightIn(min = StatusBodyMinHeight),
                    contentAlignment = Alignment.CenterStart,
                ) {
                    PreviewStatusBody(state = state, running = running)
                }
            }
        }

        // 中段：居中透明 4 态谢芙蒂，直接落在页面背景色上
        Box(
            modifier = Modifier
                .weight(1f)
                .fillMaxWidth(),
            contentAlignment = Alignment.Center,
        ) {
            ShiftyMascotView(
                running = running,
                active = mascotActive,
                modifier = Modifier.fillMaxSize(),
            )
        }

        // 底部：按中英文标签宽度比例（1.18 : 1）并排双按钮，防止英文 Compact/Larger 在窄屏截断
        CompositionLocalProvider(LocalMinimumInteractiveComponentSize provides Dp.Unspecified) {
            Row(
                modifier = Modifier.fillMaxWidth(),
                horizontalArrangement = Arrangement.spacedBy(MaaDesignTokens.Spacing.xs),
            ) {
                OverviewCompactButton(
                    icon = if (expanded) MaaIcons.ChevronUp else MaaIcons.ChevronDown,
                    label = stringResource(
                        if (expanded) R.string.tasks_preview_compact else R.string.tasks_preview_expand,
                    ),
                    enabled = true,
                    onClick = onToggleExpanded,
                    modifier = Modifier.weight(ExpandButtonWeight),
                )
                OverviewCompactButton(
                    icon = MaaIcons.Resolution,
                    label = stringResource(R.string.tasks_preview_fullscreen),
                    enabled = canEnterFullscreen,
                    onClick = onEnterFullscreen,
                    modifier = Modifier.weight(FullscreenButtonWeight),
                )
            }
        }
    }
}

@Composable
private fun PreviewStatusBody(
    state: SessionUiState,
    running: Boolean,
) {
    val active = state.runner.activeExecution
    val latest = state.runner.latestResult

    when {
        // Stopping 阶段 activeExecution 尚未清空，必须优先于运行进度分支
        state.runner.phase == RunnerPhase.Stopping -> {
            Text(
                text = stringResource(R.string.phase_stopping),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }

        running && active != null && active.totalTaskCount > 0 -> {
            val taskText = active.currentTaskLabel ?: stringResource(R.string.phase_preparing)
            val progress = (active.completedTaskCount.toFloat() / active.totalTaskCount).coerceIn(0f, 1f)
            Column(
                modifier = Modifier.fillMaxWidth(),
                verticalArrangement = Arrangement.spacedBy(MaaDesignTokens.Spacing.xs),
            ) {
                // 任务名独占整行，计数放到进度条右侧，避免窄卡里任务名只剩 6 个字
                Text(
                    text = taskText,
                    style = MaterialTheme.typography.bodySmall,
                    fontWeight = FontWeight.Medium,
                    color = MaterialTheme.colorScheme.onSurface,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Row(
                    modifier = Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(MaaDesignTokens.Spacing.xs),
                ) {
                    LinearProgressIndicator(
                        progress = { progress },
                        modifier = Modifier
                            .weight(1f)
                            .height(4.dp)
                            .clip(CircleShape),
                        color = MaterialTheme.colorScheme.primary,
                        trackColor = MaterialTheme.colorScheme.surfaceVariant,
                        strokeCap = StrokeCap.Round,
                        drawStopIndicator = {},
                    )
                    Text(
                        text = "${active.completedTaskCount}/${active.totalTaskCount}",
                        style = MaterialTheme.typography.labelSmall,
                        color = MaterialTheme.colorScheme.onSurfaceVariant,
                        maxLines = 1,
                        softWrap = false,
                    )
                }
            }
        }

        running -> {
            Text(
                text = stringResource(R.string.phase_preparing),
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
        }

        latest != null -> {
            val (displayText, isError) = formatLatestResult(latest)
            Text(
                text = displayText,
                style = MaterialTheme.typography.labelSmall,
                color = if (isError) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
        }
    }
}

@Composable
private fun formatLatestResult(result: ExecutionResult): Pair<String, Boolean> = when (result) {
    is ExecutionResult.Completed -> {
        val summary = pluralStringResource(R.plurals.result_completed, result.taskResults.size, result.taskResults.size)
        stringResource(R.string.tasks_preview_last_run, summary) to false
    }

    is ExecutionResult.CompletedWithFailures -> {
        val failedCount = result.taskResults.count { !it.success }
        val summary = pluralStringResource(R.plurals.result_completed_with_failures, failedCount, failedCount)
        stringResource(R.string.tasks_preview_last_run, summary) to true
    }

    is ExecutionResult.Cancelled ->
        stringResource(R.string.tasks_preview_last_run, stringResource(R.string.result_cancelled)) to false

    // result_failed 自带「失败：」，直接展示避免出现「上次：失败：xxx」双冒号
    is ExecutionResult.Failed ->
        stringResource(R.string.result_failed, result.reason.asString()) to true
}

@Composable
private fun OverviewCompactButton(
    icon: ImageVector,
    label: String,
    enabled: Boolean,
    onClick: () -> Unit,
    modifier: Modifier = Modifier,
) {
    val scheme = MaterialTheme.colorScheme
    MaaOutlinedButton(
        onClick = onClick,
        enabled = enabled,
        // 与下方配置行动作按钮保持同圆角档位
        shape = RoundedCornerShape(MaaTheme.style.radii.card),
        contentPadding = PaddingValues(horizontal = MaaDesignTokens.Spacing.xs, vertical = 0.dp),
        colors = ButtonDefaults.outlinedButtonColors(
            containerColor = scheme.surface,
            contentColor = scheme.primary,
            disabledContainerColor = scheme.surface,
            disabledContentColor = scheme.onSurface.copy(alpha = MaaDesignTokens.Alpha.disabledContent),
        ),
        border = BorderStroke(MaaDesignTokens.Separator.thickness, scheme.outline),
        modifier = modifier.height(OverviewButtonHeight),
    ) {
        Icon(
            imageVector = icon,
            contentDescription = null,
            modifier = Modifier.size(MaaDesignTokens.IconSize.sm),
        )
        Spacer(Modifier.width(MaaDesignTokens.Spacing.xxs))
        Text(
            text = label,
            style = MaterialTheme.typography.labelMedium,
            maxLines = 1,
            softWrap = false,
            overflow = TextOverflow.Ellipsis,
        )
    }
}

private val StatusBodyMinHeight = 32.dp
private val OverviewButtonHeight = 34.dp
private const val ExpandButtonWeight = 1.18f
private const val FullscreenButtonWeight = 1f
