/**
 * 微信「跳一跳」手机端自动跳脚本
 * ============================================================
 * 运行环境：AutoJs6（推荐）或 Auto.js / AutoX.js，Android 7.0 以上
 * 不需要 root、不需要电脑、不需要数据线。
 *
 * 原理：
 *   1. 屏幕捕获 captureScreen() 取一帧
 *   2. 颜色识别：
 *        - 棋子 = 很暗 + 低饱和（灰黑）
 *        - 目标方块 = 高饱和彩色
 *   3. 像素距离 × 按压系数 = 长按时长
 *   4. 无障碍服务 press(x, y, ms) 模拟长按蓄力
 *
 * 使用前：
 *   - 设置 → 无障碍 → 打开 AutoJs6 的无障碍服务
 *   - 首次运行会弹出「屏幕捕获」授权，点「开始」
 *   - 切回微信跳一跳，脚本在后台继续跑
 *
 * 调参：
 *   - 跳不过：把 RATIO 调大（+0.1）
 *   - 跳过头：把 RATIO 调小（-0.1）
 *   - 1260 宽屏（如 iQOO Z10 Turbo+）约 1.2
 */

// ====================== 可调参数 ======================
var RATIO = 1.2;            // 每像素按压毫秒数
var STEP = 8;               // 粗扫描步长（像素）
var FINE_STEP = 3;          // 精扫描步长
var DELAY = 1200;           // 每跳后等待毫秒
var TOP_IGNORE = 0.15;      // 顶部忽略比例（分数等 UI）
var EXCLUDE_X = 0.14;       // 排除当前方块的横向半宽（相对屏宽）
var EXCLUDE_Y = 0.07;       // 排除当前方块的纵向高度（相对屏高）
var PIECE_Y_START = 0.40;   // 棋子只在这条线以下找
var PRESS_MAX = 2000;       // 单次按压上限（毫秒）
// ======================================================

auto.waitFor();                       // 等待无障碍服务
if (!requestScreenCapture()) {        // 申请屏幕捕获权限
    toast("请求截图权限失败，请重试");
    exit();
}

var W = device.width;
var H = device.height;
var SCREEN_W = device.width;
var SCREEN_H = device.height;
console.show();
console.log("屏幕: " + W + " x " + H);
console.log("按压系数: " + RATIO + " ms/px");
console.log("切到微信跳一跳即可，停止请点 AutoJs6 的停止按钮");

/** 判断是否为"棋子"的深色像素 */
function isDark(c) {
    var r = colors.red(c), g = colors.green(c), b = colors.blue(c);
    var mx = Math.max(r, g, b), mn = Math.min(r, g, b);
    return (r + g + b) / 3 < 70 && (mx - mn) < 50;
}

/** 判断是否为"彩色方块"像素 */
function isColorful(c) {
    var r = colors.red(c), g = colors.green(c), b = colors.blue(c);
    var mx = Math.max(r, g, b), mn = Math.min(r, g, b);
    return (mx - mn) > 55 && mx > 80;
}

/**
 * 在区域内扫描满足条件的像素，返回外接框。
 * exX/exY > 0 时，排除棋子正下方的一块矩形（当前脚下方块的顶面会露出在棋子上方，
 * 必须整块排除，否则它离棋子最近，会被误判成目标）。
 */
function scanBox(img, x0, y0, x1, y1, step, pred, cx, cy, exX, exY) {
    var minX = Infinity, maxX = -Infinity;
    var minY = Infinity, maxY = -Infinity;
    for (var y = y0; y < y1; y += step) {
        for (var x = x0; x < x1; x += step) {
            var c = images.pixel(img, x, y);
            if (!pred(c)) continue;
            if (exX > 0 && Math.abs(x - cx) < exX && y > cy - exY) continue;
            if (x < minX) minX = x;
            if (x > maxX) maxX = x;
            if (y < minY) minY = y;
            if (y > maxY) maxY = y;
        }
    }
    if (maxX === -Infinity) return null;
    return { minX: minX, maxX: maxX, minY: minY, maxY: maxY };
}

/** 粗扫 + 精扫，找棋子底部中心 */
function findPiece(img) {
    var box = scanBox(
        img,
        Math.floor(W * 0.15), Math.floor(H * PIECE_Y_START),
        Math.floor(W * 0.85), Math.floor(H * 0.98),
        STEP, isDark, 0, 0, 0, 0
    );
    if (box == null) return null;

    var fine = scanBox(
        img,
        Math.max(0, box.minX - 14), Math.max(0, box.minY - 14),
        Math.min(W, box.maxX + 14), Math.min(H, box.maxY + 14),
        FINE_STEP, isDark, 0, 0, 0, 0
    );
    if (fine == null) return null;

    return { x: (fine.minX + fine.maxX) / 2, y: fine.maxY };
}

/** 粗扫 + 精扫，找目标方块上表面中心 */
function findTarget(img, piece) {
    var exX = W * EXCLUDE_X;
    var exY = H * EXCLUDE_Y;
    var box = scanBox(
        img,
        Math.floor(W * 0.05), Math.floor(H * TOP_IGNORE),
        Math.floor(W * 0.95), Math.floor(piece.y - 10),
        STEP, isColorful, piece.x, piece.y, exX, exY
    );
    if (box == null) return null;

    var fine = scanBox(
        img,
        Math.max(0, box.minX - 12), Math.max(0, box.minY - 12),
        Math.min(W, box.maxX + 12), Math.min(H, box.maxY + 12),
        FINE_STEP, isColorful, piece.x, piece.y, exX, exY
    );
    if (fine == null) return null;

    return {
        x: (fine.minX + fine.maxX) / 2,
        y: fine.minY + (fine.maxY - fine.minY) * 0.35
    };
}

/** 释放截图内存，避免长跑爆内存 */
function freeImg(img) {
    try { images.release(img); return; } catch (e) {}
    try { img.recycle(); } catch (e) {}
}

var count = 0;
var fails = 0;

while (true) {
    var img = captureScreen();
    if (img == null) {
        sleep(300);
        continue;
    }

    // 以截图实际尺寸为准（个别机型截图与 device 尺寸不一致）
    try {
        W = img.getWidth();
        H = img.getHeight();
    } catch (e) {
        W = SCREEN_W;
        H = SCREEN_H;
    }

    var piece = null, target = null;
    try {
        piece = findPiece(img);
        if (piece != null) target = findTarget(img, piece);
    } catch (e) {
        console.error("识别异常: " + e);
    }
    freeImg(img);

    if (piece == null || target == null) {
        fails++;
        console.log("识别失败 " + fails + " 次");
        if (fails >= 8) {
            console.log("连续识别失败，脚本停止（可能游戏结束或画面不对）");
            break;
        }
        sleep(500);
        continue;
    }
    fails = 0;

    var dx = target.x - piece.x;
    var dy = target.y - piece.y;
    var dist = Math.sqrt(dx * dx + dy * dy);
    var ms = Math.min(PRESS_MAX, Math.max(60, Math.round(dist * RATIO)));

    count++;
    console.log("第 " + count + " 跳 | 距离 " + Math.round(dist) +
        " px | 按压 " + ms + " ms");

    press(Math.floor(SCREEN_W / 2), Math.floor(SCREEN_H / 2), ms);
    sleep(DELAY);
}
