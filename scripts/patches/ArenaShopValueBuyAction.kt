package com.aliothmoon.maafw.remote

import com.aliothmoon.maafw.maa.MaaFrameworkLibrary
import com.aliothmoon.maafw.maa.MaaFrameworkLoader
import com.aliothmoon.maafw.maa.MaaStatus
import com.aliothmoon.maafw.third.Ln
import com.sun.jna.CallbackThreadInitializer
import com.sun.jna.Memory
import com.sun.jna.Native
import com.sun.jna.Pointer
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import java.util.concurrent.Executors
import java.util.concurrent.ThreadLocalRandom

/**
 * 竞技场商店「性价比购买」原生自定义动作：
 * 1. 读取右上角竞技场货币余额，扫描格 6（代码手册选择宝箱，5000）与格 3/4/5（代码手册，4000）未售罄项；
 * 2. 余额足够买完所有未售罄目标 → 直接按「宝箱 → 格3 → 格4 → 格5」全买（不浪费时间探查持有数）；
 * 3. 余额不足以全买：
 *    - 优先购买格 6「代码手册选择宝箱」（只要未售罄且余额 >= 5000）；
 *    - 若剩余余额仍 >= 4000 且不足以买完所有未售罄代码手册，逐格打开弹窗读取「持有数」，
 *      按持有数从少到多动态择优购买（每买 1 本对同属性剩余槽位 +25 同步更新）。
 */
internal object ArenaShopValueBuyAction {

    private const val COST_BOX = 5000
    private const val COST_MANUAL = 4000
    private const val PACK_GAIN = 25

    private data class SlotSpec(
        val id: Int,
        val label: String,
        val cost: Int,
        val soldOutRoi: IntArray,
        val clickTarget: IntArray,
    )

    private data class ManualProbe(
        val slot: SlotSpec,
        var owned: Int,
        val title: String,
        var bought: Boolean = false,
    )

    private val slot6Box = SlotSpec(
        id = 6,
        label = "代码手册选择宝箱",
        cost = COST_BOX,
        soldOutRoi = intArrayOf(515, 970, 185, 165),
        clickTarget = intArrayOf(550, 995, 110, 95),
    )

    private val manualSlotsAll = listOf(
        SlotSpec(3, "格3代码手册", COST_MANUAL, intArrayOf(515, 670, 185, 165), intArrayOf(550, 695, 110, 95)),
        SlotSpec(4, "格4代码手册", COST_MANUAL, intArrayOf(130, 970, 185, 165), intArrayOf(165, 995, 110, 95)),
        SlotSpec(5, "格5代码手册", COST_MANUAL, intArrayOf(322, 970, 185, 165), intArrayOf(357, 995, 110, 95)),
    )

    private val jsonParser = Json { ignoreUnknownKeys = true }

    /**
     * 专用纯 JVM 线程：
     * Native C++ 线程经 JNA 进入回调后，若在同线程内再调 MaaContextRunRecognitionDirect 触发嵌套 JNA eventSink，
     * libjnidispatch 退出内层回调时会误调 DetachCurrentThread 导致 Android ART SIGABRT。
     * 将实际执行切换至 JVM 原生线程（并同步等待完成）即可彻底杜绝嵌套 Attach/Detach 崩溃。
     */
    private val jvmWorker = Executors.newSingleThreadExecutor { r ->
        Thread(r, "maa-custom-action").apply { isDaemon = true }
    }

    fun createCallback(): MaaFrameworkLibrary.MaaCustomActionCallback {
        val cb = MaaFrameworkLibrary.MaaCustomActionCallback { context, _, _, _, _, _, _, _ ->
            try {
                if (context == null) return@MaaCustomActionCallback 0
                val lib = MaaFrameworkLoader.library ?: return@MaaCustomActionCallback 0
                jvmWorker.submit<Byte> {
                    try {
                        run(lib, context)
                    } catch (e: Throwable) {
                        Ln.w("ArenaShopValueBuy: worker error: ${e.message}")
                        1
                    }
                }.get()
            } catch (e: Throwable) {
                Ln.w("ArenaShopValueBuy: unexpected error: ${e.message}")
                1 // 返回成功以免阻断后续废铁商店与回大厅
            }
        }
        runCatching {
            Native.setCallbackThreadInitializer(cb, CallbackThreadInitializer(true, false, "maa-native-cb"))
        }
        return cb
    }

    private fun run(lib: MaaFrameworkLibrary, ctx: Pointer): Byte {
        val tasker = lib.MaaContextGetTasker(ctx) ?: return 1
        val ctrl = lib.MaaTaskerGetController(tasker) ?: return 1
        val imgBuf = lib.MaaImageBufferCreate() ?: return 1
        val zeroRect = Memory(16).apply { clear() }

        try {
            if (!waitShopReady(lib, ctx, tasker, ctrl, imgBuf)) {
                Ln.w("ArenaShopValueBuy: arena shop header not ready, skip")
                return 1
            }

            var initialFunds = readArenaFunds(lib, ctx, tasker, ctrl, imgBuf)
            if (initialFunds == null) {
                humanSleep(450, 750)
                initialFunds = readArenaFunds(lib, ctx, tasker, ctrl, imgBuf)
            }
            if (initialFunds == null) {
                Ln.w("ArenaShopValueBuy: failed to OCR arena currency, aborting safely")
                return 1
            }
            var funds: Int = initialFunds

            if (!captureFrame(lib, ctrl, imgBuf)) return 1
            val boxAvail = !isSlotSoldOut(lib, ctx, tasker, imgBuf, slot6Box)
            val availManuals = manualSlotsAll.filter { !isSlotSoldOut(lib, ctx, tasker, imgBuf, it) }

            val totalNeeded = (if (boxAvail) COST_BOX else 0) + availManuals.size * COST_MANUAL
            Ln.i("ArenaShopValueBuy: funds=$funds, boxAvail=$boxAvail, availManuals=${availManuals.map { it.id }}, totalNeeded=$totalNeeded")

            if (totalNeeded == 0) {
                Ln.i("ArenaShopValueBuy: all target slots already sold out")
                return 1
            }
            if (funds < COST_MANUAL) {
                Ln.i("ArenaShopValueBuy: funds=$funds < $COST_MANUAL, skip all")
                return 1
            }

            // 余额充足：直接全买（宝箱优先 → 格3 → 格4 → 格5），免探查
            if (funds >= totalNeeded) {
                if (boxAvail && !isStopping(lib, tasker)) {
                    buySlot(lib, ctx, tasker, ctrl, imgBuf, zeroRect, slot6Box)
                }
                for (slot in availManuals) {
                    if (isStopping(lib, tasker)) break
                    buySlot(lib, ctx, tasker, ctrl, imgBuf, zeroRect, slot)
                }
                return 1
            }

            // 余额不足以全部买完：先保选择宝箱，再按持有数从少到多买代码手册
            if (boxAvail && funds >= COST_BOX && !isStopping(lib, tasker)) {
                if (buySlot(lib, ctx, tasker, ctrl, imgBuf, zeroRect, slot6Box)) {
                    funds = readArenaFunds(lib, ctx, tasker, ctrl, imgBuf) ?: (funds - COST_BOX)
                    Ln.i("ArenaShopValueBuy: bought box, remaining funds=$funds")
                }
            }

            if (availManuals.isEmpty() || funds < COST_MANUAL || isStopping(lib, tasker)) {
                return 1
            }

            val canBuyCount = funds / COST_MANUAL
            if (canBuyCount >= availManuals.size) {
                for (slot in availManuals) {
                    if (isStopping(lib, tasker)) break
                    buySlot(lib, ctx, tasker, ctrl, imgBuf, zeroRect, slot)
                }
                return 1
            }

            // 探查所有未售罄代码手册的持有数
            val probes = mutableListOf<ManualProbe>()
            for (slot in availManuals) {
                if (isStopping(lib, tasker)) return 1
                val probe = probeManualSlot(lib, ctx, tasker, ctrl, imgBuf, zeroRect, slot)
                if (probe != null) {
                    probes += probe
                }
            }

            if (probes.isEmpty()) {
                Ln.w("ArenaShopValueBuy: no manual slots could be probed")
                return 1
            }

            // 动态择优购买：每轮选当前持有数最少的槽位购买，买完给同属性剩余槽位 +25
            var boughtCount = 0
            while (boughtCount < canBuyCount && funds >= COST_MANUAL && !isStopping(lib, tasker)) {
                val target = probes
                    .filter { !it.bought }
                    .minWithOrNull(compareBy<ManualProbe> { it.owned }.thenBy { it.slot.id })
                    ?: break
                Ln.i("ArenaShopValueBuy: picking slot ${target.slot.id} (${target.title}, owned=${target.owned}), funds=$funds")
                val ok = buySlot(lib, ctx, tasker, ctrl, imgBuf, zeroRect, target.slot)
                target.bought = true
                if (!ok) {
                    Ln.w("ArenaShopValueBuy: purchase failed on slot ${target.slot.id}, stop buying")
                    break
                }
                boughtCount++
                if (target.title.isNotEmpty()) {
                    probes.filter { !it.bought && it.title == target.title }.forEach { it.owned += PACK_GAIN }
                }
                funds = readArenaFunds(lib, ctx, tasker, ctrl, imgBuf) ?: (funds - COST_MANUAL)
            }
            return 1
        } finally {
            lib.MaaImageBufferDestroy(imgBuf)
        }
    }

    private fun probeManualSlot(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        ctrl: Pointer,
        imgBuf: Pointer,
        zeroRect: Memory,
        slot: SlotSpec,
    ): ManualProbe? {
        clickRect(lib, ctx, zeroRect, slot.clickTarget)
        if (!waitModalOpen(lib, ctx, tasker, ctrl, imgBuf)) {
            Ln.w("ArenaShopValueBuy: modal did not open when probing slot ${slot.id}")
            dismissOverlaysAndWaitShop(lib, ctx, tasker, ctrl, imgBuf, zeroRect)
            return null
        }

        val ownedText = ocrText(lib, ctx, tasker, imgBuf, intArrayOf(210, 525, 300, 62))
        val titleText = ocrText(lib, ctx, tasker, imgBuf, intArrayOf(140, 315, 440, 72))
        val owned = parseOwnedCount(ownedText) ?: Int.MAX_VALUE
        Ln.i("ArenaShopValueBuy: probed slot ${slot.id} -> title='$titleText', ownedRaw='$ownedText', owned=$owned")

        // 关闭弹窗回到商店页
        clickCancelModal(lib, ctx, tasker, ctrl, imgBuf, zeroRect)
        dismissOverlaysAndWaitShop(lib, ctx, tasker, ctrl, imgBuf, zeroRect)
        return ManualProbe(slot = slot, owned = owned, title = titleText.trim())
    }

    private fun buySlot(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        ctrl: Pointer,
        imgBuf: Pointer,
        zeroRect: Memory,
        slot: SlotSpec,
    ): Boolean {
        clickRect(lib, ctx, zeroRect, slot.clickTarget)
        if (!waitModalOpen(lib, ctx, tasker, ctrl, imgBuf)) {
            Ln.w("ArenaShopValueBuy: modal did not open for slot ${slot.id}")
            dismissOverlaysAndWaitShop(lib, ctx, tasker, ctrl, imgBuf, zeroRect)
            return false
        }

        // 检查余额不足弹窗或确认购买按钮
        val insf = ocrText(lib, ctx, tasker, imgBuf, intArrayOf(120, 420, 480, 340))
        if (insf.contains("不足") || insf.contains("无法购买")) {
            Ln.w("ArenaShopValueBuy: insufficient funds modal detected on slot ${slot.id}")
            clickCancelModal(lib, ctx, tasker, ctrl, imgBuf, zeroRect)
            dismissOverlaysAndWaitShop(lib, ctx, tasker, ctrl, imgBuf, zeroRect)
            return false
        }

        val buyBox = matchTemplate(lib, ctx, tasker, imgBuf, "shop/btn_confirm_buy.png", intArrayOf(350, 920, 240, 240), 0.85)
        if (buyBox == null) {
            Ln.w("ArenaShopValueBuy: confirm buy button not found on slot ${slot.id}")
            clickCancelModal(lib, ctx, tasker, ctrl, imgBuf, zeroRect)
            dismissOverlaysAndWaitShop(lib, ctx, tasker, ctrl, imgBuf, zeroRect)
            return false
        }

        clickRect(lib, ctx, zeroRect, buyBox)
        humanSleep(900, 1350)
        dismissOverlaysAndWaitShop(lib, ctx, tasker, ctrl, imgBuf, zeroRect)
        return true
    }

    private fun clickCancelModal(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        ctrl: Pointer,
        imgBuf: Pointer,
        zeroRect: Memory,
    ) {
        if (captureFrame(lib, ctrl, imgBuf)) {
            val cancelBox = matchTemplate(lib, ctx, tasker, imgBuf, "shop/btn_confirm_cancel.png", intArrayOf(110, 920, 240, 240), 0.82)
            if (cancelBox != null) {
                clickRect(lib, ctx, zeroRect, cancelBox)
                humanSleep(550, 850)
                return
            }
        }
        // 兜底点取消区
        clickRect(lib, ctx, zeroRect, intArrayOf(165, 1028, 160, 56))
        humanSleep(550, 850)
    }

    private fun dismissOverlaysAndWaitShop(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        ctrl: Pointer,
        imgBuf: Pointer,
        zeroRect: Memory,
    ) {
        val deadline = System.currentTimeMillis() + 7500L
        while (System.currentTimeMillis() < deadline && !isStopping(lib, tasker)) {
            if (!captureFrame(lib, ctrl, imgBuf)) {
                humanSleep(280, 420)
                continue
            }
            // 1. 先做 10ms 极速校验：若已回到未变暗的亮白竞技场商店且无弹窗，直接返回
            val headerOk = matchTemplate(lib, ctx, tasker, imgBuf, "shop/arena_shop_header.png", intArrayOf(105, 450, 220, 75), 0.85) != null
            val modalAbsent = matchTemplate(lib, ctx, tasker, imgBuf, "shop/modal_header_buy.png", intArrayOf(240, 170, 240, 140), 0.82) == null
            val brightBg = hasBrightShopBg(lib, ctx, tasker, imgBuf)
            if (headerOk && modalAbsent && brightBg) {
                humanSleep(320, 520)
                return
            }
            // 2. 若仍有购买确认弹窗未关闭，点取消
            val cancelBox = matchTemplate(lib, ctx, tasker, imgBuf, "shop/btn_confirm_cancel.png", intArrayOf(110, 920, 240, 240), 0.82)
            if (cancelBox != null) {
                clickRect(lib, ctx, zeroRect, cancelBox)
                humanSleep(550, 850)
                continue
            }
            // 3. 清理奖励遮罩（「点击领取奖励 / 奖励 / 获得道具 / 点击空白处关闭」）
            val rewardText = ocrText(lib, ctx, tasker, imgBuf, intArrayOf(120, 180, 480, 960))
            if (rewardText.contains("点击领取奖励") ||
                rewardText.contains("点击空白") ||
                rewardText.contains("获得道具") ||
                rewardText.contains("点击画面") ||
                (rewardText.contains("奖励") && !rewardText.contains("竞技场商店"))
            ) {
                clickRect(lib, ctx, zeroRect, intArrayOf(220, 1140, 280, 80))
                humanSleep(650, 950)
                continue
            }
            humanSleep(320, 480)
        }
    }

    private fun hasBrightShopBg(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        imgBuf: Pointer,
    ): Boolean {
        val param = """{"roi":[330,460,120,45],"lower":[220,220,220],"upper":[255,255,255],"count":600}"""
        val recoId = lib.MaaContextRunRecognitionDirect(ctx, "ColorMatch", param, imgBuf)
        if (recoId == 0L) return true
        return readRecoDetail(lib, tasker, recoId)?.hit == true
    }

    private fun waitShopReady(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        ctrl: Pointer,
        imgBuf: Pointer,
    ): Boolean {
        val deadline = System.currentTimeMillis() + 4000L
        while (System.currentTimeMillis() < deadline && !isStopping(lib, tasker)) {
            if (captureFrame(lib, ctrl, imgBuf) &&
                matchTemplate(lib, ctx, tasker, imgBuf, "shop/arena_shop_header.png", intArrayOf(105, 450, 220, 75), 0.85) != null
            ) {
                return true
            }
            humanSleep(250, 400)
        }
        return false
    }

    private fun waitModalOpen(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        ctrl: Pointer,
        imgBuf: Pointer,
    ): Boolean {
        val deadline = System.currentTimeMillis() + 3800L
        while (System.currentTimeMillis() < deadline && !isStopping(lib, tasker)) {
            humanSleep(300, 450)
            if (captureFrame(lib, ctrl, imgBuf) &&
                matchTemplate(lib, ctx, tasker, imgBuf, "shop/modal_header_buy.png", intArrayOf(240, 170, 240, 140), 0.82) != null
            ) {
                return true
            }
        }
        return false
    }

    private fun readArenaFunds(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        ctrl: Pointer,
        imgBuf: Pointer,
    ): Int? {
        if (!captureFrame(lib, ctrl, imgBuf)) return null
        val text = ocrText(lib, ctx, tasker, imgBuf, intArrayOf(555, 558, 155, 46))
        val parsed = parseCurrency(text)
        Ln.i("ArenaShopValueBuy: OCR funds raw='$text' -> parsed=$parsed")
        return parsed
    }

    private fun isSlotSoldOut(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        imgBuf: Pointer,
        slot: SlotSpec,
    ): Boolean {
        val text = ocrText(lib, ctx, tasker, imgBuf, slot.soldOutRoi)
        return text.contains("售罄") || text.contains("售馨") || text.contains("售磬") || text.contains("0/1")
    }

    private fun parseCurrency(raw: String): Int? {
        val cleaned = raw.replace(",", "").replace("，", "").replace(" ", "").trim()
        if (cleaned.isEmpty()) return null
        val kMatch = Regex("""(\d+(?:\.\d+)?)[Kk]""").find(cleaned)
        if (kMatch != null) {
            return (kMatch.groupValues[1].toDoubleOrNull()?.times(1000.0))?.toInt()
        }
        val numMatch = Regex("""\d+""").find(cleaned) ?: return null
        return numMatch.value.toIntOrNull()
    }

    private fun parseOwnedCount(raw: String): Int? {
        val cleaned = raw.replace(",", "").replace("，", "").replace(" ", "").trim()
        if (cleaned.isEmpty()) return null
        val m = Regex("""(?:持有数\D*)?(\d+)""").find(cleaned) ?: return null
        return m.groupValues[1].toIntOrNull()
    }

    private fun captureFrame(lib: MaaFrameworkLibrary, ctrl: Pointer, imgBuf: Pointer): Boolean {
        val id = lib.MaaControllerPostScreencap(ctrl)
        if (id == 0L || lib.MaaControllerWait(ctrl, id) != MaaStatus.SUCCEEDED) return false
        return lib.MaaControllerCachedImage(ctrl, imgBuf).toInt() != 0 &&
            lib.MaaImageBufferIsEmpty(imgBuf).toInt() == 0
    }

    private fun ocrText(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        imgBuf: Pointer,
        roi: IntArray,
    ): String {
        val param = """{"roi":[${roi[0]},${roi[1]},${roi[2]},${roi[3]}]}"""
        val recoId = lib.MaaContextRunRecognitionDirect(ctx, "OCR", param, imgBuf)
        if (recoId == 0L) return ""
        val detail = readRecoDetail(lib, tasker, recoId) ?: return ""
        return extractOcrTexts(detail.detailJson)
    }

    private fun matchTemplate(
        lib: MaaFrameworkLibrary,
        ctx: Pointer,
        tasker: Pointer,
        imgBuf: Pointer,
        template: String,
        roi: IntArray,
        threshold: Double,
    ): IntArray? {
        val param = """{"template":"$template","roi":[${roi[0]},${roi[1]},${roi[2]},${roi[3]}],"threshold":$threshold}"""
        val recoId = lib.MaaContextRunRecognitionDirect(ctx, "TemplateMatch", param, imgBuf)
        if (recoId == 0L) return null
        val detail = readRecoDetail(lib, tasker, recoId) ?: return null
        return if (detail.hit) detail.box else null
    }

    private data class RecoDetail(val hit: Boolean, val box: IntArray, val detailJson: String)

    private fun readRecoDetail(lib: MaaFrameworkLibrary, tasker: Pointer, recoId: Long): RecoDetail? {
        val nodeBuf = lib.MaaStringBufferCreate() ?: return null
        val algoBuf = lib.MaaStringBufferCreate() ?: run { lib.MaaStringBufferDestroy(nodeBuf); return null }
        val detailBuf = lib.MaaStringBufferCreate() ?: run {
            lib.MaaStringBufferDestroy(nodeBuf); lib.MaaStringBufferDestroy(algoBuf); return null
        }
        val hitMem = Memory(1).apply { clear() }
        val boxMem = Memory(16).apply { clear() }
        return try {
            val ok = lib.MaaTaskerGetRecognitionDetail(
                tasker, recoId, nodeBuf, algoBuf, hitMem, boxMem, detailBuf, null, null
            ).toInt() != 0
            if (!ok) null else RecoDetail(
                hit = hitMem.getByte(0).toInt() != 0,
                box = intArrayOf(boxMem.getInt(0), boxMem.getInt(4), boxMem.getInt(8), boxMem.getInt(12)),
                detailJson = lib.MaaStringBufferGet(detailBuf).orEmpty(),
            )
        } finally {
            lib.MaaStringBufferDestroy(nodeBuf)
            lib.MaaStringBufferDestroy(algoBuf)
            lib.MaaStringBufferDestroy(detailBuf)
        }
    }

    private fun extractOcrTexts(detailJson: String): String {
        if (detailJson.isBlank()) return ""
        return runCatching {
            val root = jsonParser.parseToJsonElement(detailJson).jsonObject
            val arr = (root["all"] ?: root["filtered"])?.jsonArray
            if (arr != null && arr.isNotEmpty()) {
                arr.mapNotNull { (it as? JsonObject)?.get("text")?.jsonPrimitive?.content }.joinToString(" ")
            } else {
                root["best"]?.jsonObject?.get("text")?.jsonPrimitive?.content.orEmpty()
            }
        }.getOrDefault("")
    }

    private fun clickRect(lib: MaaFrameworkLibrary, ctx: Pointer, zeroRect: Memory, rect: IntArray) {
        val param = """{"target":[${rect[0]},${rect[1]},${rect[2]},${rect[3]}]}"""
        lib.MaaContextRunActionDirect(ctx, "Click", param, zeroRect, "")
        humanSleep(520, 920)
    }

    private fun isStopping(lib: MaaFrameworkLibrary, tasker: Pointer): Boolean =
        lib.MaaTaskerStopping(tasker).toInt() != 0

    private fun humanSleep(minMs: Long, maxMs: Long) {
        val ms = ThreadLocalRandom.current().nextLong(minMs, maxMs + 1)
        runCatching { Thread.sleep(ms) }
    }
}
